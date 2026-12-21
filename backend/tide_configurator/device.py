"""SSH transport to the recorder's Unix socket; credentials stay in memory."""
import errno
import hashlib
import json
import os
from ipaddress import ip_address
from pathlib import Path, PurePosixPath
import re
import shlex
import socket
from contextlib import contextmanager
from dataclasses import replace
import stat
import tempfile
import threading
import time
import uuid
from urllib.request import ProxyHandler, build_opener, urlopen
import yaml

import paramiko
from .boards import Board, load_board
from .vio import validate_package

ROOT = Path(__file__).resolve().parents[2]
STARTUP_SCRIPT = '/etc/init.d/S99z_tidesense_startup'


def _host_name(host, port):
    return host if port == 22 else f'[{host}]:{port}'


def _matches_host(name, lookup):
    if name.startswith(b'|1|'):
        try:
            return paramiko.HostKeys.hash_host(lookup, name.decode('ascii')).encode() == name
        except (ValueError, AssertionError):
            return False  # Leave malformed hashes untouched.
    return name == lookup.encode()


def _remove_host_keys(path, lookup):
    # Preserve comments, aliases, marked entries and key types unknown to Paramiko.
    try:
        original = path.read_bytes()
    except FileNotFoundError:
        return False
    output = []
    for line in original.splitlines(keepends=True):
        fields = line.split(None, 2)
        if len(fields) == 3 and not fields[0].startswith((b'#', b'@')):
            names = fields[0].split(b',')
            keep = [name for name in names if not _matches_host(name, lookup)]
            if not keep:
                continue
            if keep != names:
                line = line.replace(fields[0], b','.join(keep), 1)
        output.append(line)
    updated = b''.join(output)
    if updated == original:
        return False
    temp = tempfile.NamedTemporaryFile(dir=path.parent, delete=False)
    temporary = Path(temp.name)
    try:
        with temp:
            temp.write(updated)
        temporary.chmod(stat.S_IMODE(path.stat().st_mode))
        if path.read_bytes() != original:
            raise RuntimeError('SSH 指纹文件已更改，请重试')
        temporary.replace(path)
    finally:
        temporary.unlink(missing_ok=True)
    return True


def unpack_pose_config(settings):
    # Existing firmware transports one YAML-compatible JSON object under "mavlink".
    # Its enabled flag only controls UART. The frame and mount apply to both outputs.
    config = settings.get('mavlink')
    if config:
        enabled = config.get('enabled', True)
        frame = config.get('output_frame', 'frd' if enabled else None)
        if frame in ('frd', 'flu'):
            settings['output_frame'] = frame
        settings['mount_rpy_deg'] = config.get('mount_rpy_deg')
        settings['mavlink'] = ({'baud': config.get('baud', 115200), 'system_id': config.get('system_id', 1)}
                               if enabled else None)
    return settings


class Device:
    def __init__(self, workspace: Path, board_id: str = 'tidesense'):
        self.workspace = workspace
        self.client = None
        self._connection = None
        self.daemon = None
        self.link = None
        self.preview_url = None
        self.http_base = None
        self.http_token = None
        self.lock = threading.RLock()
        self.control_lock = threading.RLock()
        self.info = {'connected': False}
        self.remote = None
        self.board = load_board(board_id)

    @property
    def recorder_path(self):
        return self.board.recorder

    def require_stereo(self):
        if self.board.camera_count != 2:
            raise ValueError(f'{self.board.model} 不支持此双目功能')

    def require_vio(self):
        if self.board.vio is None:
            raise ValueError(f'{self.board.model} 不支持 VIO')

    def _nano_sd_mount(self, board):
        mounts = []
        for line in self.execute(['cat', '/proc/mounts']).splitlines():
            fields = line.split()
            if len(fields) < 3 or not re.fullmatch(r'/dev/mmcblk0(?:p[1-9][0-9]*)?', fields[0]):
                continue
            target = re.sub(r'\\(040|011|012|134)', lambda match: chr(int(match[1], 8)), fields[1])
            mount = PurePosixPath(target)
            if mount.is_absolute() and mount != PurePosixPath('/') and '..' not in mount.parts:
                mounts.append(mount)
        configured = PurePosixPath(board.data_dir)
        return configured if configured in mounts else next(iter(mounts), None)

    def _vio_board(self, *, require_sd=False):
        board = self.board
        if board.id != 'tidesense_nano':
            return board
        mount = self._nano_sd_mount(board)
        if mount is None:
            if require_sd:
                raise RuntimeError('请先挂载 Nano 的 SD 卡')
            return board
        configured_mount = PurePosixPath(board.data_dir)
        if mount == configured_mount:
            return board
        paths = {'data_dir': str(mount)}
        for field in ('vio', 'vio_config', 'vio_output', 'camera_settings'):
            path = PurePosixPath(getattr(board, field))
            if path.is_relative_to(configured_mount):
                paths[field] = str(mount / path.relative_to(configured_mount))
        return replace(board, **paths)

    def _startup(self, *arguments):
        self.require_stereo()
        if self.execute(['sh', '-c', 'if [ -x "$1" ]; then echo yes; fi', 'sh', STARTUP_SCRIPT]) != 'yes':
            raise RuntimeError('请先更新设备固件以启用开机设置')
        try:
            return self.execute([STARTUP_SCRIPT, *arguments])
        except RuntimeError as exc:
            if 'configure requires' in str(exc) or 'usage:' in str(exc) or 'start-vio.sh: not found' in str(exc):
                raise RuntimeError('请更新设备固件中的 S99z_tidesense_startup 和 start-vio.sh 以共用 VIO 配置') from exc
            raise

    def startup_settings(self):
        with self.lock:
            return unpack_pose_config(json.loads(self._startup('settings')))

    def startup_settings_save(self, program, uvc_profile):
        with self.lock:
            return unpack_pose_config(json.loads(self._startup('configure', program, uvc_profile)))

    def vio_settings_save(self, jpeg_quality, *, ros=True, output_frame=None, mount_rpy_deg=None, mavlink=None):
        with self.lock:
            self.require_stereo()
            if type(jpeg_quality) is not int or not 0 <= jpeg_quality <= 99:
                raise ValueError('JPEG 质量必须在 0..99 之间')
            if jpeg_quality == 50:
                raise ValueError('JPEG 质量 50 是编码器保留值，请使用 49 或 51')
            if jpeg_quality and not ros:
                raise ValueError('发送 ROS 2 图像需要先开启 ROS 2 VIO 消息')
            mode = 'pose_images' if jpeg_quality else 'pose' if ros else 'off'
            host, device, domain = self._vio_dds(ros)
            # Older clients can change just ROS/image publishing. The board writes
            # the whole configuration on configure-vio, so retain the installation.
            if output_frame is None:
                previous = self.startup_settings()
                output_frame = previous.get('output_frame')
                mount_rpy_deg = previous.get('mount_rpy_deg')
            config = ''
            if output_frame is not None:
                if 'output_frame' not in self.execute([self.board.vio, '--help']):
                    raise RuntimeError('请先部署支持共用输出坐标系的新版 SchurVINS')
                config = json.dumps(dict(mavlink or {}, enabled=mavlink is not None, output_frame=output_frame,
                                         mount_rpy_deg=mount_rpy_deg), allow_nan=False)
            saved = self._startup('configure-vio', mode, device, host, domain, str(jpeg_quality or 49), config)
            return unpack_pose_config(json.loads(saved))

    def startup_uvc_stop(self):
        with self.lock:
            self._startup('stop-uvc')
            return {'ok': True}

    def camera_settings(self):
        with self.lock:
            path = self._vio_board().camera_settings
            values, _ = self._read_camera_settings(path)
            return {'exposure_max_us': int(values.get('exposure_max_us', '500')),
                    'left_inverted': values.get('left_inverted') == '1',
                    'right_inverted': values.get('right_inverted') == '1',
                    'source': 'file' if 'exposure_max_us' in values else 'default',
                    'path': path}

    def _read_camera_settings(self, path):
        client = self.client
        with self._ssh_deadline(client):
            sftp = client.open_sftp()
            try:
                with sftp.open(path, 'rb') as source:
                    data = source.read(4097)
            except OSError as exc:
                if exc.errno != errno.ENOENT:
                    raise
                return {}, []
            finally:
                sftp.close()
        if len(data) > 4096:
            raise RuntimeError('设备相机设置文件过长')
        try:
            lines = data.decode('ascii').splitlines()
        except UnicodeDecodeError as exc:
            raise RuntimeError('设备相机设置文件不是 ASCII 文本') from exc
        values = {}
        preserved = []
        has_gyro_filter = False
        for line in lines:
            if not line.strip() or line.lstrip().startswith('#'):
                preserved.append(line)
                continue
            key, separator, value = map(str.strip, line.partition('='))
            if key == 'gyro_filter_mode' and separator:
                preserved.append(line)
                has_gyro_filter = True
                continue
            valid = (key == 'exposure_max_us' and re.fullmatch(r'[1-9][0-9]*', value)
                     and int(value) <= 50000
                     or key in ('left_inverted', 'right_inverted') and value in ('0', '1'))
            if not valid or key in values:
                raise RuntimeError(f'设备相机设置文件无效：{line}')
            values[key] = value
        if not values and not has_gyro_filter:
            raise RuntimeError('设备相机设置文件无效：缺少相机设置')
        return values, preserved

    def camera_settings_save(self, exposure_max_us: int,
                             left_inverted: bool | None = None, right_inverted: bool | None = None):
        with self.lock:
            nano = self.board.id == 'tidesense_nano'
            minimum = 10 if nano else 1
            if type(exposure_max_us) is not int or not minimum <= exposure_max_us <= 50000:
                raise ValueError(f'自动曝光上限必须在 {minimum}..50000 µs 之间')
            if nano:
                if right_inverted:
                    raise ValueError('Nano 是单目相机，不支持右目倒置')
                right_inverted = False
            board = self._vio_board(require_sd=True)
            if nano:
                try:
                    self.execute(['mountpoint', '-q', board.data_dir])
                except RuntimeError as exc:
                    raise RuntimeError('Nano SD 卡未挂载，无法保存相机设置') from exc
            help_text = self.execute([self.recorder_path, '--help'])
            if 'TIDE_CAM_CONFIG_PATH' not in help_text:
                raise RuntimeError('设备录制器版本过旧，请先更新后再修改曝光上限')
            values, preserved = self._read_camera_settings(board.camera_settings)
            values['exposure_max_us'] = str(exposure_max_us)
            for key, enabled in (('left_inverted', left_inverted), ('right_inverted', right_inverted)):
                if enabled is not None:
                    values[key] = '1' if enabled else '0'
                # An omitted key means normal orientation and is accepted by older recorders.
                if values.get(key) == '0':
                    del values[key]
            # Nano's tide_cam maps left_inverted to its only sensor. Its help lists only the config path.
            if not nano and ('left_inverted' in values or 'right_inverted' in values) and 'left_inverted' not in help_text:
                raise RuntimeError('设备录制器版本过旧，请先更新后再设置相机倒置')
            contents = '\n'.join(preserved + [f'{key}={value}' for key, value in values.items()]) + '\n'
            if len(contents) > 4096:
                raise RuntimeError('设备相机设置文件过长')
            destination = board.camera_settings
            parent = str(PurePosixPath(destination).parent)
            temporary = str(PurePosixPath(parent) / ('.camera.conf.' + uuid.uuid4().hex + '.tmp'))
            self.execute(['mkdir', '-p', parent])
            sftp = self.client.open_sftp()
            try:
                sftp.get_channel().settimeout(15)
                with sftp.open(temporary, 'wb') as target:
                    target.write(contents.encode('ascii'))
                    target.flush()
                self.execute(['mv', '-f', temporary, destination])
            except Exception:
                try:
                    sftp.remove(temporary)
                except OSError:
                    pass
                raise
            finally:
                sftp.close()
            return self.camera_settings()

    @property
    def _uvc_script(self):
        self.require_stereo()
        return self.board.data_dir.rstrip('/') + '/tidesense-uvc/run.sh'

    def uvc_phase_status(self):
        with self.lock:
            return json.loads(self.execute([self._uvc_script, 'phase-status']))

    def uvc_phase_start(self):
        with self.lock:
            self.execute([self._uvc_script, 'apply-phase'])
            return self._wait_for_uvc(self.uvc_phase_status,
                                      lambda status: status['phase_status'] != 'measuring',
                                      timeout=85)

    def uvc_events_start(self, profile='events50'):
        # Only the 50 fps profile tracks lamp phase. A failed phase lock can
        # still leave a live 50 fps stream, whereas events210 must report idle.
        accepted = {'events50': ('locked', 'fallback', 'failed'), 'events210': ('idle',)}
        if profile not in accepted:
            raise ValueError('未知的双目模拟事件档位')
        with self.lock:
            self.execute([self._uvc_script, 'apply-profile', profile])
            status = self._wait_for_uvc(self.uvc_phase_status,
                                        lambda item: item.get('phase_status') != 'measuring', timeout=150)
            if status.get('live_profile') != profile or status.get('phase_status') not in accepted[profile]:
                raise RuntimeError(f'设备未确认双目模拟事件档 {profile}，请检查固件版本和 UVC 日志')
            return status

    def uvc_auto_start(self, phase_lock=False):
        with self.lock:
            self.execute([self._uvc_script, 'apply-phase-ae' if phase_lock else 'apply-auto'])
            status = self._wait_for_uvc(self.uvc_phase_status,
                                        lambda item: item['phase_status'] != 'measuring', timeout=65)
            if phase_lock and status.get('phase_status') == 'fallback':
                return status
            if status.get('live_profile') != ('400p50-ae-lock' if phase_lock else '400p50-ae'):
                raise RuntimeError('50 fps 自动曝光启动失败，请检查设备 UVC 日志')
            return status

    def measure_light(self, identifier, progress=None):
        self.require_stereo()
        if not re.fullmatch(r'[0-9a-f]{32}', identifier):
            raise ValueError('测光任务 ID 无效')
        with self.lock:
            self.execute([self._uvc_script, 'meter-light', identifier])

            def status():
                current = json.loads(self.execute([self._uvc_script, 'meter-status']))
                if current.get('id') != identifier:
                    raise RuntimeError('设备测光任务标识不匹配')
                if progress:
                    progress(current.get('stage', 'capturing'))
                return current

            result = self._wait_for_uvc(status, lambda item: item.get('state') in ('complete', 'failed'), timeout=100)
            remote = str(PurePosixPath(self._uvc_script).parent / 'light-meter' / identifier)
            if result['state'] != 'complete':
                log = self.execute(['tail', '-c', '3000', remote + '/log'])
                raise RuntimeError('测光或恢复 UVC 失败：' + log[-1800:])
            if progress:
                progress('downloading')
            client = self.client
            with self._ssh_deadline(client):
                with client.open_sftp() as sftp:
                    sftp.get_channel().settimeout(15)
                    with sftp.open(remote + '/survey.bin', 'rb') as source:
                        data = source.read(8192*104+1)
                    if not data or len(data) > 8192*104:
                        raise RuntimeError('设备测光数据为空或超出长度限制')
                    with sftp.open(remote + '/log', 'rb') as source:
                        log_data = source.read(65536)
            folder = self.workspace / 'light-meter' / identifier
            folder.mkdir(parents=True, exist_ok=True)
            destination = folder / 'samples.bin'
            destination.write_bytes(data)
            (folder / 'device.log').write_bytes(log_data)
            return destination, result.get('restored_profile', '')

    def _wait_for_uvc(self, read_status, completed, timeout=65):
        connection = self._connection
        if not connection:
            raise RuntimeError('UVC 正在重新启动，请重新连接设备后查看设置')
        return self._wait_for_device(connection, read_status, completed, timeout,
                                     '等待 UVC 重新启动超时，请重新连接后查看状态')

    def _wait_for_device(self, connection, read_status, completed, timeout, timeout_message):
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            time.sleep(1)
            try:
                transport = self.client.get_transport() if self.client else None
                if transport is None or not transport.is_active():
                    self.drop_connection()
                    self.connect(*connection)
                result = read_status()
            except (OSError, EOFError, RuntimeError, ValueError, paramiko.SSHException):
                self.drop_connection()
                continue
            if completed(result):
                return result
        raise RuntimeError(timeout_message)

    def reboot(self):
        with self.lock:
            connection = self._connection
            if not connection:
                raise ValueError('请先连接设备')
            boot_id_path = ['cat', '/proc/sys/kernel/random/boot_id']
            boot_id = self.execute(boot_id_path)
            if not boot_id:
                raise RuntimeError('无法读取设备启动标识')
            self._close_session()
            self.execute(['sh', '-c', '''
                export PATH=/sbin:/usr/sbin:/bin:/usr/bin
                if [ "$(id -u)" != 0 ]; then
                    echo '请使用 root 账户重启设备' >&2
                    exit 1
                fi
                command -v reboot >/dev/null && command -v nohup >/dev/null || exit 1
                nohup sh -c 'sleep 1; exec reboot' </dev/null >/dev/null 2>&1 &
            '''])
            self._wait_for_device(connection, lambda: self.execute(boot_id_path),
                                  lambda current: bool(current) and current != boot_id, 90,
                                  '等待设备重启超时，请检查设备连接')

    @contextmanager
    def _ssh_deadline(self, client, timeout=15):
        if not client:
            raise ConnectionError('设备连接已中断，请重新连接')
        transport = client.get_transport()
        if transport is None or not transport.is_active():
            raise ConnectionError('设备连接已中断，请重新连接')
        expired = threading.Event()

        def abort():
            expired.set()
            transport.close()

        # The channel timeout does not cover the SSH exec/subsystem reply.
        deadline = threading.Timer(timeout, abort)
        deadline.daemon = True
        deadline.start()
        try:
            yield
        finally:
            deadline.cancel()
            if expired.is_set():
                raise TimeoutError('设备 SSH 响应超时')

    def execute(self, arguments):
        client = self.client
        with self._ssh_deadline(client):
            _, output, error = client.exec_command(shlex.join(arguments), timeout=15)
            try:
                data = output.read().decode(errors='replace')
                errors = error.read().decode(errors='replace')
                if output.channel.recv_exit_status():
                    raise RuntimeError(errors.strip() or data.strip() or '设备命令失败')
                return data.strip()
            finally:
                output.channel.close()

    def _board_script(self, name, *arguments, timeout=30):
        self.require_vio()
        if not self.client:
            raise RuntimeError('请先连接设备')
        if name not in {'vio-status.sh', 'vio-start.sh', 'vio-stop.sh',
                        'vio-deploy.sh', 'vio-apply.sh'}:
            raise ValueError('未知板级脚本')
        nano_actions = {'vio-start.sh': 'start', 'vio-stop.sh': 'stop', 'vio-status.sh': 'status'}
        if self.board.id == 'tidesense_nano' and name in nano_actions:
            arguments = (nano_actions[name], *arguments)
            name = 'vio-control.sh'
        script = (ROOT / 'boards' / self.board.id / name).read_bytes()
        client = self.client
        with self._ssh_deadline(client, timeout=timeout):
            channel = client.get_transport().open_session(timeout=10)
            channel.settimeout(timeout)
            try:
                channel.exec_command('sh -s -- ' + shlex.join(str(arg) for arg in arguments))
                channel.sendall(script)
                channel.shutdown_write()
                output = channel.makefile('rb').read().decode(errors='replace').strip()
                error = channel.makefile_stderr('rb').read().decode(errors='replace').strip()
                if channel.recv_exit_status():
                    raise RuntimeError(error[-2000:] or output[-2000:] or '板端脚本执行失败')
                return output
            finally:
                channel.close()

    def vio_status(self):
        with self.lock:
            if self.board.vio is None:
                return {'state': 'unsupported'}
            board = self._vio_board()
            output = self._board_script('vio-status.sh', board.vio)
            status, _, environment = output.partition('\n')
            state, _, value = status.partition(' ')
            if state not in ('running', 'external', 'stopped'):
                raise RuntimeError('设备返回了无效的 VIO 状态')
            result = dict(state=state, pid=int(value) if value.isdigit() else None,
                          path=board.vio, config=board.vio_config,
                          log=board.vio_output + ('/configurator-live.log'
                              if board.id == 'tidesense_nano' else '/vio.log'))
            if environment:
                options = dict(line.split('=', 1) for line in environment.splitlines() if '=' in line)
                if 'SCHUR_ROS' in options:
                    quality = options.get('SCHUR_JPEG_QUALITY', '0')
                    images = quality.isdecimal() and int(quality) > 0
                    if images:
                        result['jpeg_quality'] = int(quality)
                    result['vio_output'] = ('off' if options['SCHUR_ROS'] == '0' else
                                            'pose_images' if images else 'pose')
                if 'TIDE_VIO_MAVLINK' in options:
                    result['mavlink'] = json.loads(options['TIDE_VIO_MAVLINK'] or 'null')
                    unpack_pose_config(result)
            try:
                parts = self.execute(['sha256sum', board.vio_config]).split()
                digest = parts[0] if parts else ''
                if not re.fullmatch(r'[0-9a-f]{64}', digest):
                    raise RuntimeError('设备返回的配置 SHA-256 无效')
                result['config_sha256'] = digest
            except RuntimeError:
                result['config_sha256'] = None
            if state == 'stopped':
                try:
                    lines = self.execute(['tail', '-n', '40', result['log']]).splitlines()
                    prefix = 'Live OpenVINS: ' if board.id == 'tidesense_nano' else 'Error: '
                    errors = [line.split(prefix, 1)[1] for line in lines if prefix in line]
                    if errors:
                        result['last_error'] = errors[-1]
                except RuntimeError:
                    pass  # No VIO run has written a log yet.
            return result

    def ros_addresses(self):
        if not self.client:
            raise ConnectionError('请先连接设备')
        connection = self.client.get_transport().sock
        return (str(ip_address(connection.getsockname()[0])),
                str(ip_address(connection.getpeername()[0])))

    def _vio_dds(self, enabled):
        if not enabled:
            return '127.0.0.1', '127.0.0.1', '0'
        host, device = self.ros_addresses()
        domain = os.environ.get('ROS_DOMAIN_ID', '0')
        if not domain.isdecimal() or not 0 <= int(domain) <= 232:
            raise ValueError('ROS_DOMAIN_ID 必须在 0..232 之间')
        return host, device, domain

    def vio_start(self, options=None):
        with self.lock:
            if self.remote:
                raise RuntimeError('启动 VIO 前请先关闭采集预览')
            if self.vio_status()['state'] != 'stopped':
                raise RuntimeError('VIO 已在运行')
            board = self._vio_board(require_sd=True)
            if board.camera_count == 1:
                if options is not None:
                    raise ValueError('Nano 的 OpenVINS 支持位姿和跟踪状态输出')
                host, device, domain = self._vio_dds(True)
                self._board_script('vio-start.sh', board.vio, board.vio_config,
                                   board.vio_output, board.camera_settings,
                                   device, host, int(domain), 0, timeout=20)
            else:
                if options is not None:
                    self.vio_settings_save(**options)
                self._startup('start-vio')
            status = self.vio_status()
            if status['state'] == 'stopped':
                raise RuntimeError('VIO 启动后立即退出；请查看设备日志')
            return status

    def vio_stop(self):
        with self.lock:
            self._board_script('vio-stop.sh', self._vio_board().vio, timeout=25)
            return self.vio_status()

    def cpu_counters(self):
        # The heartbeat uses its own SSH channel, independently of long device
        # operations. Its caller closes the transport if the probe times out.
        first = self.execute(['cat', '/proc/stat']).splitlines()[0].split()
        if first[0] != 'cpu' or len(first) < 5:
            raise RuntimeError('设备返回了无效的 CPU 统计')
        ticks = [int(value) for value in first[1:]]
        # guest/guest_nice are already included in user/nice by Linux.
        return sum(ticks[:8]), ticks[3] + (ticks[4] if len(ticks) > 4 else 0)

    def vio_deploy(self, package: Path, progress):
        with self.lock:
            if self.vio_status()['state'] != 'stopped':
                raise RuntimeError('请先停止 VIO 再部署')
            board = self._vio_board(require_sd=True)
            format = validate_package(package, board)
            install = PurePosixPath(board.vio).parent
            stage_root = board.data_dir.rstrip('/')
            if board.id == 'tidesense_nano':
                stage_root = str(install.parent)
                self.execute(['mountpoint', '-q', stage_root])
            stage = stage_root + '/.tide-configurator-vio-' + uuid.uuid4().hex[:12]
            archive = stage + '/package.tar' + ('.gz' if format == 'gz' else '')
            sftp = self.client.open_sftp()
            sftp.get_channel().settimeout(60)
            try:
                sftp.mkdir(stage, mode=0o700)
                try:
                    sftp.put(str(package), archive, callback=lambda sent, total: progress('device_upload', sent, total))
                except Exception:
                    try:
                        sftp.remove(archive)
                        sftp.rmdir(stage)
                    except OSError:
                        pass
                    raise
            finally:
                sftp.close()
            progress('install', 0, 0)
            try:
                output = self._board_script('vio-deploy.sh', archive,
                                            str(install), stage, format, timeout=120)
                lines = output.splitlines()
                return {'path': str(install),
                        'backup': next((line.removeprefix('backup ') for line in lines
                                        if line.startswith('backup ')), '')}
            except Exception:
                # The board script removes its own stage. Clean up if SSH failed before it ran.
                try:
                    sftp = self.client.open_sftp()
                    try:
                        sftp.remove(archive)
                        sftp.rmdir(stage)
                    finally:
                        sftp.close()
                except OSError:
                    pass
                raise

    def vio_apply_nano(self, folder: Path):
        from tide_calibration.openvins import CONFIG_FILES
        with self.lock:
            if self.board.id != 'tidesense_nano' or self.vio_status()['state'] != 'stopped':
                raise ValueError('请连接 Nano 并停止实时采集')
            board = self._vio_board(require_sd=True)
            install = str(PurePosixPath(board.vio).parent)
            stage = install + '/.config-upload-' + uuid.uuid4().hex
            names = [*CONFIG_FILES]
            if (folder / 'camera.conf').is_file():
                names.append('camera.conf')
            sftp = self.client.open_sftp()
            try:
                sftp.mkdir(stage)
                try:
                    for name in names:
                        path = folder / name
                        if path.is_symlink() or not path.is_file():
                            raise ValueError('Nano 标定文件缺失或无效')
                        sftp.put(str(path), stage + '/' + name)
                    result = self._board_script('vio-apply.sh', install, stage)
                except Exception:
                    try:
                        self._remove_owned(sftp, stage)
                    except OSError:
                        pass
                    raise
            finally:
                sftp.close()
            return {'path': install + '/config', 'backup': result.removeprefix('backup ')}

    def vio_apply(self, config: Path):
        with self.lock:
            self.require_stereo()
            if self.vio_status()['state'] != 'stopped':
                raise RuntimeError('请先停止 VIO 再应用标定配置')
            checksum = hashlib.sha256(config.read_bytes()).hexdigest()
            destination = PurePosixPath(self.board.vio_config)
            temporary = str(destination.parent / ('.' + destination.name + '.' + uuid.uuid4().hex + '.tmp'))
            sftp = self.client.open_sftp()
            sftp.get_channel().settimeout(60)
            try:
                sftp.put(str(config), temporary)
            except Exception:
                try:
                    sftp.remove(temporary)
                except OSError:
                    pass
                raise
            finally:
                sftp.close()
            try:
                output = self._board_script('vio-apply.sh', str(destination), temporary,
                                            checksum, timeout=30)
            except Exception:
                try:
                    sftp = self.client.open_sftp()
                    try:
                        sftp.remove(temporary)
                    finally:
                        sftp.close()
                except OSError:
                    pass
                raise
            backup = next((line.removeprefix('backup ') for line in output.splitlines()
                           if line.startswith('backup ')), '')
            return {'path': str(destination), 'backup': backup, 'sha256': checksum}

    def close_session(self):
        with self.lock:
            self._close_session()

    def _nano_status(self, board: Board):
        # The bare SDK can report device status without any camera userspace.
        result = self.execute(['sh', '-c', """
            if [ -x "$1" ]; then echo preview_service; fi
            if [ -L /sys/bus/i2c/devices/0-0070/driver ]; then echo sensor_bound; fi
            for device in /sys/bus/iio/devices/iio:device*; do
                case "$(cat "$device/name" 2>/dev/null)" in
                    "$2"_accel) echo accelerometer ;;
                    "$2"_gyro) echo gyroscope ;;
                esac
            done
        """, 'sh', board.recorder, board.imu_name]).splitlines()
        return {name: name in result for name in
                ('preview_service', 'sensor_bound', 'accelerometer', 'gyroscope')}

    def _recording_free_bytes(self, board: Board):
        if board.id == 'tidesense_nano':
            # An empty mount directory lives on NOR and must not count as recording space.
            mount = self._nano_sd_mount(board)
            if mount is None:
                return None
            disk = self.execute(['sh', '-c', 'if mountpoint -q "$1"; then df -Pk "$1"; fi',
                                 'sh', str(mount)])
            if not disk:
                return None
        else:
            disk = self.execute(['df', '-Pk', board.data_dir])
        return int(disk.splitlines()[-1].split()[3]) * 1024

    def nano_status(self):
        with self.lock:
            if not self.info.get('connected') or self.board.id != 'tidesense_nano':
                raise ValueError('请先连接 TideSense Nano')
            status = self._nano_status(self.board)
            self.info = {**self.info, 'nano': status, 'free_bytes': self._recording_free_bytes(self.board)}
            return status

    def forget_host_key(self, host, port):
        with self.lock:
            if self.client or self.info.get('connected'):
                raise RuntimeError('请先断开当前设备')
            path = (Path.home() / '.ssh' / 'known_hosts').resolve()
            return _remove_host_keys(path, _host_name(host, port))

    def connect(self, host, port, username, password, board_id='tidesense'):
        with self.lock:
            if self.client:
                raise RuntimeError('请先断开当前设备')
            board = load_board(board_id)
            client = paramiko.SSHClient()
            known_hosts = Path.home() / '.ssh' / 'known_hosts'
            known_hosts.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if known_hosts.exists():
                # Read existing entries without letting AutoAddPolicy rewrite the shared file.
                client.load_system_host_keys(str(known_hosts))
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                client.connect(host, port=port, username=username, password=password or None,
                               timeout=8, banner_timeout=8, auth_timeout=8,
                               look_for_keys=not bool(password), allow_agent=not bool(password))
                key = client.get_transport().get_remote_server_key()
                if client.get_host_keys():
                    # Only the newly accepted key is in the writable key set.
                    with known_hosts.open('a+b') as entries:
                        if entries.tell():
                            entries.seek(-1, os.SEEK_END)
                            if entries.read(1) != b'\n':
                                entries.write(b'\n')
                        entries.write(f'{_host_name(host, port)} {key.get_name()} {key.get_base64()}\n'.encode())
                self.client = client
                kernel = self.execute(['uname', '-r'])
                architecture = self.execute(['uname', '-m'])
                if architecture != board.architecture:
                    raise RuntimeError(f'板型 {board.id} 需要 {board.architecture}，设备报告 {architecture}')
                free_bytes = self._recording_free_bytes(board)
                nano = self._nano_status(board) if board.id == 'tidesense_nano' else None
                info = dict(connected=True, host=host, port=port, username=username,
                            board=board.id, model=board.model, architecture=architecture, kernel=kernel,
                            camera_count=board.camera_count, free_bytes=free_bytes,
                            fingerprint=key.fingerprint)
                if nano is not None:
                    info['nano'] = nano
                self.board = board
                self.info = info
                self._connection = (host, port, username, password, board_id)
                return self.info
            except Exception:
                client.close()
                self.client = None
                raise

    def _relay(self):
        if self.link and not self.link[0].closed:
            return self.link
        channel = self.client.get_transport().open_session(timeout=5)
        channel.settimeout(5)
        channel.exec_command(shlex.join([self.recorder_path, '--relay', self.remote + '/control.sock']))
        self.link = channel, channel.makefile('rb')
        return self.link

    def request(self, command):
        with self.control_lock:
            if not self.client or not self.remote:
                raise RuntimeError('请先启动设备预览')
            channel, reader = self._relay()
            try:
                channel.sendall((json.dumps(command) + '\n').encode())
                line = reader.readline(200000)
                if not line or not line.endswith(b'\n'):
                    raise RuntimeError('录制器连接已关闭')
                message = json.loads(line)
                if not message.get('ok'):
                    raise RuntimeError(message.get('error', '录制器拒绝命令'))
                return message
            except (OSError, ValueError, EOFError, RuntimeError):
                channel.close()
                self.link = None
                raise

    def _preview_info(self, message):
        port = message.get('preview_port')
        if type(port) is not int or not 0 < port < 65536 or not self.http_token:
            raise RuntimeError('录制器没有提供有效的 HTTP 预览地址')
        host = self.info['host']
        if ':' in host:
            host = '[' + host + ']'
        self.http_base = f'http://{host}:{port}/{self.http_token}'
        if message.get('state') == 'files':
            self.preview_url = None
        elif self.board.id == 'tidesense_nano':
            self.preview_url = f'/api/preview/stream.mjpg?session={self.http_token}'
        else:
            self.preview_url = self.http_base + '/stream.mjpg'
        return message

    def open_preview_stream(self, session):
        with self.lock:
            if (self.board.id != 'tidesense_nano' or not self.preview_url or
                    session != self.http_token or not self.http_base):
                return None
            url = self.http_base + '/stream.mjpg'
        return build_opener(ProxyHandler({})).open(url, timeout=5)

    def capture_profile(self):
        profile = json.loads(self.execute([self.recorder_path, '--camera-profile']))
        modes = profile.get('modes') if isinstance(profile, dict) else None
        if (not isinstance(modes, list) or not modes or
                any(not isinstance(mode, list) or len(mode) != 2 or
                    any(type(size) is not int or not 0 < size <= 4096 for size in mode) for mode in modes) or
                profile.get('default_mode') not in modes):
            raise ValueError('设备返回了无效的采集能力')
        return profile

    def preview(self, width=None, height=None):
        with self.lock:
            if self.remote:
                try:
                    message = self.request({'command': 'status'})
                    if message['state'] != 'files':
                        return self._preview_info(message)
                    self._close_session()
                except (OSError, RuntimeError):
                    if self.daemon and not self.daemon.exit_status_ready():
                        raise
                    self._release_session()
            return self._launch(width, height)

    def _ensure_http(self):
        with self.lock:
            if self.remote:
                try:
                    self.request({'command': 'status'})
                    return
                except (OSError, RuntimeError):
                    if self.daemon and not self.daemon.exit_status_ready():
                        raise
                    self._release_session()
            self._launch(0, 0, files_only=True)

    def _launch(self, width, height, files_only=False):
        with self.lock:
            if not self.client:
                raise RuntimeError('请先连接设备')
            try:
                self.execute(['test', '-x', self.recorder_path])
            except RuntimeError as exc:
                raise RuntimeError(f'设备上没有可执行录制器：{self.recorder_path}') from exc
            remote = '/tmp/tide-configurator-' + uuid.uuid4().hex[:10]
            sftp = self.client.open_sftp()
            sftp.get_channel().settimeout(15)
            created = False
            try:
                sftp.mkdir(remote, mode=0o700)
                created = True
            except Exception:
                if created:
                    try:
                        self._remove_owned(sftp, remote)
                    except Exception:
                        pass
                raise
            finally:
                sftp.close()
            self.remote = remote
            self.http_token = uuid.uuid4().hex
            try:
                arguments = [self.recorder_path, '--file-server' if files_only else '--session',
                             '--socket', remote + '/control.sock', '--http-token', self.http_token]
                if not files_only and width is not None and height is not None:
                    arguments += ['--width', str(width), '--height', str(height)]
                # Dropbear's non-login PATH omits /sbin, where SDK devmem lives.
                environment = ['env', 'PATH=/usr/sbin:/usr/bin:/sbin:/bin']
                if not files_only:
                    settings = self._vio_board().camera_settings
                    if self.board.id == 'tidesense_nano':
                        # The recorder copies camera.conf at record time, but applies it at preview start.
                        # Keep the active settings stable if the user edits the next session's settings.
                        snapshot = remote + '/camera.conf'
                        self.execute(['sh', '-ec', 'if [ -f "$1" ]; then cp "$1" "$2"; fi',
                                      'sh', settings, snapshot])
                        settings = snapshot
                    environment.append('TIDE_CAM_CONFIG_PATH=' + settings)
                command = shlex.join(environment + arguments)
                self.daemon = self.client.get_transport().open_session()
                self.daemon.exec_command('exec ' + command + ' > ' + shlex.quote(remote + '/session.log') + ' 2>&1')
                deadline = time.monotonic() + 25
                while time.monotonic() < deadline:
                    try:
                        message = self.request({'command': 'status'})
                        if message['state'] == ('files' if files_only else 'preview'):
                            return self._preview_info(message)
                    except (OSError, RuntimeError, ValueError):
                        if self.link:
                            self.link[0].close()
                            self.link = None
                    if self.daemon.exit_status_ready():
                        break
                    time.sleep(.25)
                error = self.execute(['tail', '-n', '12', remote + '/session.log'])
                if 'Camera is in use' in error:
                    raise RuntimeError('相机正被其他采集程序占用，请先停止该程序后重试。')
                raise RuntimeError('采集启动失败：' + error[-2000:])
            except Exception:
                if self.daemon and not self.daemon.exit_status_ready():
                    try:
                        self.request({'command': 'close'})
                    except Exception:
                        pass
                    deadline = time.monotonic() + 8
                    while not self.daemon.exit_status_ready() and time.monotonic() < deadline:
                        time.sleep(.05)
                if not self.daemon or self.daemon.exit_status_ready():
                    self._release_session()
                raise

    def _release_session(self):
        """Release an exited session while retaining the SSH device connection."""
        if self.link:
            self.link[0].close()
        self.link = None
        self.preview_url = self.http_base = self.http_token = None
        if self.daemon:
            self.daemon.close()
        if self.client and self.remote:
            try:
                sftp = self.client.open_sftp()
                sftp.get_channel().settimeout(5)
                try:
                    try:
                        path = self.remote + '/session.log'
                        length = sftp.stat(path).st_size
                        with sftp.open(path) as log:
                            log.seek(max(0, length-65536))
                            (self.workspace / 'device-last.log').write_bytes(log.read())
                    except OSError:
                        pass
                    self._remove_owned(sftp, self.remote)
                finally:
                    sftp.close()
            except Exception:
                # A disconnected transport can leave /tmp files; sensors are already closed.
                pass
        self.daemon = self.remote = None

    def _remove_owned(self, sftp, path):
        # Only our marked calibration workspace or freshly allocated session directory.
        for entry in sftp.listdir_attr(path):
            child = path + '/' + entry.filename
            if stat.S_ISDIR(entry.st_mode):
                self._remove_owned(sftp, child)
            else:
                sftp.remove(child)
        sftp.rmdir(path)

    def delete_recording(self, path, recording_id):
        """Remove one identified recording, never a shared workspace or another capture."""
        nano = self.board.id == 'tidesense_nano'
        with self.lock:
            if not self.client or not self.info.get('connected'):
                raise ValueError('请先连接录制所在的设备再删除')
            data_dir = self._recording_data_dir()
            remote = PurePosixPath(path)
            if nano:
                remote = self._nano_recording_path(remote, recording_id, data_dir)
            if (not remote.is_absolute() or '..' in remote.parts or
                    remote in (data_dir, data_dir / 'tide-configurator') or
                    data_dir not in remote.parents):
                raise ValueError('录制目录不在可删除的设备数据区')
            sftp = self.client.open_sftp()
            try:
                try:
                    folder = sftp.lstat(str(remote))
                except OSError as exc:
                    if getattr(exc, 'errno', None) == 2:
                        return
                    raise
                if not stat.S_ISDIR(folder.st_mode):
                    raise ValueError('设备上的录制目录不是普通目录')
                with sftp.open(str(remote / 'camera-config.yaml'), 'r') as source:
                    config = yaml.safe_load(source.read())
                if not isinstance(config, dict) or config.get('recording_id') != recording_id:
                    raise ValueError('设备录制编号不匹配，拒绝删除')
                allowed = {'COMPLETE', 'INCOMPLETE', 'camera-config.yaml', 'frames.bin',
                           'imu-source.yaml', 'imu.csv', 'metadata.yaml', 'camera.conf'}
                if nano:
                    allowed.update({'progress', 'progress.tmp'})
                entries = sftp.listdir_attr(str(remote))
                if any(entry.filename not in allowed or not stat.S_ISREG(entry.st_mode)
                       for entry in entries):
                    raise ValueError('录制目录包含未知文件，拒绝删除')
                for entry in entries:
                    sftp.remove(str(remote / entry.filename))
                sftp.rmdir(str(remote))
                if nano and remote.parent.name == 'tide-configurator-nano':
                    try:
                        sftp.remove(str(remote) + '.log')
                    except FileNotFoundError:
                        pass
            finally:
                sftp.close()

    def failure(self, fallback):
        """Recover the native failure after its control socket has closed."""
        if not self.client or not self.remote:
            return fallback, False
        try:
            # The preview socket can close during teardown, before the main
            # thread has written its final error to session.log.
            deadline = time.monotonic() + 1.5
            while self.daemon and not self.daemon.exit_status_ready() and time.monotonic() < deadline:
                time.sleep(.05)
            log = self.execute(['tail', '-c', '8192', self.remote + '/session.log'])
            (self.workspace / 'device-last.log').write_text(log + '\n')
            for line in reversed(log.splitlines()):
                if line.startswith('Session error: '):
                    reason = line.removeprefix('Session error: ')
                    if 'Recording queue full' in reason:
                        reason = '录制失败：图像压缩或写盘速度跟不上采集，写入队列已满；数据不完整，请重新录制。'
                    else:
                        reason = '录制器退出：' + reason
                    return reason, True
        except Exception:
            pass
        return fallback, False

    def _recording_data_dir(self):
        return PurePosixPath(self._vio_board(require_sd=True).data_dir)

    def start(self, kind, output, seconds):
        with self.lock:
            data_dir = self._recording_data_dir()
            if self.board.id == 'tidesense_nano' and not self.preview_url:
                if self.vio_status()['state'] != 'stopped':
                    raise ValueError('请先停止 VIO')
                current = self.preview()
            else:
                current = self.request({'command': 'status'})
            if current['state'] != 'preview':
                raise RuntimeError('录制器正在录制或保存，请等待完成')
            root = str(data_dir / 'tide-configurator')
            recording_id = uuid.uuid4().hex
            sftp = self.client.open_sftp()
            try:
                try:
                    root_entry = sftp.lstat(root)
                    if not stat.S_ISDIR(root_entry.st_mode):
                        raise RuntimeError('设备工作目录必须为真实目录，不能是符号链接')
                except OSError as exc:
                    if exc.errno != errno.ENOENT:
                        raise
                    sftp.mkdir(root)
                try:
                    with sftp.open(root + '/.owner') as marker:
                        owner = marker.read()
                except OSError as exc:
                    if exc.errno != errno.ENOENT:
                        raise
                    with sftp.open(root + '/.owner', 'w') as marker:
                        marker.write('TideConfigurator\n')
                    owner = b'TideConfigurator\n'
                if owner != b'TideConfigurator\n':
                    raise RuntimeError('设备工作目录不属于 TideConfigurator')
                if kind == 'calibration':
                    output = root + '/calibration-' + recording_id
                elif not output:
                    output = root + '/dataset-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
                else:
                    path = PurePosixPath(output)
                    if not path.is_absolute() or '..' in path.parts or path in (PurePosixPath('/'), data_dir, PurePosixPath(root)):
                        raise RuntimeError('请指定一个新的数据集目录')
                    if self.board.id == 'tidesense_nano' and data_dir not in path.parents:
                        raise RuntimeError('请将 Nano 的录制保存到 SD 卡')
                    output = str(path)
                    try:
                        sftp.lstat(output)
                    except IOError:
                        pass
                    else:
                        raise RuntimeError('数据集目录已存在，请指定新路径')
                response = self.request({'command': 'start', 'output': output, 'seconds': seconds, 'recording_id': recording_id})
                return output, response
            finally:
                sftp.close()

    def stop_recording(self):
        return self.request({'command': 'stop'})

    def _nano_recording_path(self, path, identifier, data_dir):
        if path.is_absolute() and '..' not in path.parts:
            if data_dir in path.parents:
                return path
            if path.parent.name == 'tide-configurator' or (
                    path.parent.name == 'tide-configurator-nano' and path.name == f'capture-{identifier}'):
                return data_dir / path.parent.name / path.name
        raise ValueError('Nano 录制目录不在 SD 卡上')

    def retrieve(self, remote, local, progress, expected_id=None):
        if self.board.id == 'tidesense_nano':
            remote = str(self._nano_recording_path(PurePosixPath(remote), expected_id, self._recording_data_dir()))
        client = self.client
        report = progress
        def progress(done, total):
            if self.client is not client:
                raise ConnectionError('设备连接已中断，请重新连接')
            report(done, total)
        self._ensure_http()
        token = uuid.uuid4().hex
        authorized = False
        try:
            try:
                manifest = self.request({'command': 'download', 'output': remote,
                                         'recording_id': expected_id or '', 'token': token})
            except RuntimeError as exc:
                if 'has been replaced' in str(exc):
                    raise RuntimeError('设备上的临时录制已被替换，无法取回所选录制') from exc
                raise
            authorized = True
            names = {'frames.bin', 'imu.csv', 'metadata.yaml', 'camera-config.yaml', 'imu-source.yaml'}
            files = manifest.get('files', [])
            if any(f.get('name') == 'camera.conf' for f in files):
                names.add('camera.conf')
            if (len(files) != len(names) or {f.get('name') for f in files} != names
                    or any(type(f.get('size')) is not int or f['size'] <= 0 for f in files)):
                raise RuntimeError('设备返回了无效的录制文件清单')
            total = sum(f['size'] for f in files)
            local.mkdir()
            (local / 'INCOMPLETE').touch()
            done = 0
            progress(done, total)
            for entry in files:
                url = self.http_base + '/download/' + token + '/' + entry['name']
                received = 0
                with urlopen(url, timeout=20) as response, (local / entry['name']).open('wb') as output:
                    if int(response.headers.get('Content-Length', -1)) != entry['size']:
                        raise RuntimeError('下载文件长度与授权清单不一致')
                    while block := response.read(512*1024):
                        output.write(block)
                        received += len(block)
                        progress(done + received, total)
                if received != entry['size']:
                    raise RuntimeError('HTTP 下载中断，录制文件不完整')
                done += received
            config = yaml.safe_load((local / 'camera-config.yaml').read_bytes())
            if config.get('recording_id') != expected_id:
                raise RuntimeError('设备上的临时录制已被替换，无法取回所选录制')
            (local / 'INCOMPLETE').rename(local / 'COMPLETE')
        finally:
            if authorized and self.client is client:
                try:
                    self.request({'command': 'download_release', 'token': token})
                except (OSError, RuntimeError):
                    pass

    def _close_session(self):
        if not self.remote:
            return
        try:
            response = self.request({'command': 'status'})
        except (OSError, EOFError, RuntimeError, socket.timeout):
            response = None
        if response and response['state'] in ('recording', 'preparing', 'finalizing'):
            raise RuntimeError('请先停止录制并等待保存完成')
        try:
            self.request({'command': 'close'})
        except (OSError, EOFError, RuntimeError):
            pass
        if self.daemon:
            deadline = time.monotonic() + 8
            while not self.daemon.exit_status_ready() and time.monotonic() < deadline:
                time.sleep(.05)
            if not self.daemon.exit_status_ready():
                raise RuntimeError('采集进程尚未退出，请稍后重试断开连接')
        self._release_session()

    def disconnect(self):
        with self.lock:
            transport = self.client.get_transport() if self.client else None
            if self.client and (transport is None or not transport.is_active()):
                self.drop_connection()
                return
            self._close_session()
            if self.client:
                self.client.close()
            self.client = self.daemon = self.remote = self._connection = None
            self.info = {'connected': False}

    def drop_connection(self):
        """Discard a lost connection locally; never wait for remote cleanup."""
        client, daemon, link = self.client, self.daemon, self.link
        self.client = self.daemon = self.remote = self.link = self._connection = None
        self.preview_url = self.http_base = self.http_token = None
        self.info = {'connected': False}
        if client:
            client.close()
        if daemon:
            daemon.close()
        if link:
            link[0].close()
