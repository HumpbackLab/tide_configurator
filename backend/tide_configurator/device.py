"""SSH transport to the recorder's Unix socket; credentials stay in memory."""
import base64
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
import stat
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
        self.nano_capture = None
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

    def _startup(self, *arguments):
        self.require_stereo()
        if self.execute(['sh', '-c', 'if [ -x "$1" ]; then echo yes; fi', 'sh', STARTUP_SCRIPT]) != 'yes':
            raise RuntimeError('请先更新设备固件以启用开机设置')
        return self.execute([STARTUP_SCRIPT, *arguments])

    def startup_settings(self):
        with self.lock:
            return json.loads(self._startup('settings'))

    def startup_settings_save(self, program, uvc_profile, vio_output):
        with self.lock:
            self.require_stereo()
            host, device = self.ros_addresses()
            domain = os.environ.get('ROS_DOMAIN_ID', '0')
            return json.loads(self._startup('configure', program, uvc_profile, vio_output,
                                            device, host, domain))

    def startup_uvc_stop(self):
        with self.lock:
            self._startup('stop-uvc')
            return {'ok': True}

    def camera_settings(self):
        with self.lock:
            self.require_stereo()
            values, _ = self._read_camera_settings()
            return {'exposure_max_us': int(values.get('exposure_max_us', '500')),
                    'left_inverted': values.get('left_inverted') == '1',
                    'right_inverted': values.get('right_inverted') == '1',
                    'source': 'file' if 'exposure_max_us' in values else 'default',
                    'path': self.board.camera_settings}

    def _read_camera_settings(self):
        client = self.client
        with self._ssh_deadline(client):
            sftp = client.open_sftp()
            try:
                with sftp.open(self.board.camera_settings, 'rb') as source:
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
            self.require_stereo()
            if type(exposure_max_us) is not int or not 1 <= exposure_max_us <= 50000:
                raise ValueError('自动曝光上限必须在 1..50000 µs 之间')
            help_text = self.execute([self.recorder_path, '--help'])
            if 'TIDE_CAM_CONFIG_PATH' not in help_text:
                raise RuntimeError('设备录制器版本过旧，请先更新后再修改曝光上限')
            values, preserved = self._read_camera_settings()
            values['exposure_max_us'] = str(exposure_max_us)
            for key, enabled in (('left_inverted', left_inverted), ('right_inverted', right_inverted)):
                if enabled is not None:
                    values[key] = '1' if enabled else '0'
                # An omitted key means normal orientation and is accepted by older recorders.
                if values.get(key) == '0':
                    del values[key]
            if ('left_inverted' in values or 'right_inverted' in values) and 'left_inverted' not in help_text:
                raise RuntimeError('设备录制器版本过旧，请先更新后再设置相机倒置')
            contents = '\n'.join(preserved + [f'{key}={value}' for key, value in values.items()]) + '\n'
            if len(contents) > 4096:
                raise RuntimeError('设备相机设置文件过长')
            destination = self.board.camera_settings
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
                        'vio-deploy.sh', 'vio-apply.sh', 'capture.sh'}:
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
            output = self._board_script('vio-status.sh', self.board.vio)
            state, _, value = output.partition(' ')
            if state not in ('running', 'external', 'stopped'):
                raise RuntimeError('设备返回了无效的 VIO 状态')
            result = dict(state=state, pid=int(value) if value.isdigit() else None,
                          path=self.board.vio, config=self.board.vio_config,
                          log=self.board.vio_output + ('/configurator-live.log'
                              if self.board.id == 'tidesense_nano' else '/vio.log'))
            try:
                parts = self.execute(['sha256sum', self.board.vio_config]).split()
                digest = parts[0] if parts else ''
                if not re.fullmatch(r'[0-9a-f]{64}', digest):
                    raise RuntimeError('设备返回的配置 SHA-256 无效')
                result['config_sha256'] = digest
            except RuntimeError:
                result['config_sha256'] = None
            if state == 'stopped':
                try:
                    lines = self.execute(['tail', '-n', '40', result['log']]).splitlines()
                    prefix = 'Live OpenVINS: ' if self.board.id == 'tidesense_nano' else 'Error: '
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

    def vio_start(self, jpeg_quality=0):
        with self.lock:
            if type(jpeg_quality) is not int or not 0 <= jpeg_quality <= 99:
                raise ValueError('JPEG 质量必须在 0..99 之间')
            if jpeg_quality == 50:
                raise ValueError('JPEG 质量 50 是编码器保留值，请使用 49 或 51')
            if jpeg_quality and self.board.camera_count == 1:
                raise ValueError('Nano 的 OpenVINS 支持位姿和跟踪状态输出')
            if self.remote:
                raise RuntimeError('启动 VIO 前请先关闭采集预览')
            if self.vio_status()['state'] != 'stopped':
                raise RuntimeError('VIO 已在运行')
            local_address, peer_address = self.ros_addresses()
            domain = int(os.environ.get('ROS_DOMAIN_ID', '0'))
            if not 0 <= domain <= 232:
                raise ValueError('ROS_DOMAIN_ID 必须在 0..232 之间')
            self._board_script('vio-start.sh', self.board.vio, self.board.vio_config,
                               self.board.vio_output, self.board.camera_settings,
                               peer_address, local_address, domain, jpeg_quality, timeout=20)
            status = self.vio_status()
            if status['state'] == 'stopped':
                raise RuntimeError('VIO 启动后立即退出；请查看设备日志')
            return status

    def vio_stop(self):
        with self.lock:
            self._board_script('vio-stop.sh', self.board.vio, timeout=25)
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
            format = validate_package(package, self.board)
            install = PurePosixPath(self.board.vio).parent
            stage_root = self.board.data_dir.rstrip('/')
            if self.board.id == 'tidesense_nano':
                stage_root = str(install.parent)
                try:
                    self.execute(['mountpoint', '-q', stage_root])
                except RuntimeError as exc:
                    raise RuntimeError(f'请先挂载 Nano 的 SD 卡到 {stage_root}') from exc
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
            install = str(PurePosixPath(self.board.vio).parent)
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

    def nano_status(self):
        with self.lock:
            if not self.info.get('connected') or self.board.id != 'tidesense_nano':
                raise ValueError('请先连接 TideSense Nano')
            status = self._nano_status(self.board)
            self.info = {**self.info, 'nano': status}
            return status

    def connect(self, host, port, username, password, board_id='tidesense'):
        with self.lock:
            if self.client:
                raise RuntimeError('请先断开当前设备')
            board = load_board(board_id)
            client = paramiko.SSHClient()
            known_hosts = Path.home() / '.ssh' / 'known_hosts'
            known_hosts.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
            if known_hosts.exists():
                client.load_host_keys(str(known_hosts))
            client.set_missing_host_key_policy(paramiko.AutoAddPolicy())
            try:
                client.connect(host, port=port, username=username, password=password or None,
                               timeout=8, banner_timeout=8, auth_timeout=8,
                               look_for_keys=not bool(password), allow_agent=not bool(password))
                client.save_host_keys(str(known_hosts))
                self.client = client
                kernel = self.execute(['uname', '-r'])
                architecture = self.execute(['uname', '-m'])
                if architecture != board.architecture:
                    raise RuntimeError(f'板型 {board.id} 需要 {board.architecture}，设备报告 {architecture}')
                disk = self.execute(['df', '-Pk', board.data_dir]).splitlines()[-1].split()
                nano = self._nano_status(board) if board.id == 'tidesense_nano' else None
                key = client.get_transport().get_remote_server_key()
                info = dict(connected=True, host=host, port=port, username=username,
                            board=board.id, model=board.model, architecture=architecture, kernel=kernel,
                            camera_count=board.camera_count, free_bytes=int(disk[3]) * 1024,
                            fingerprint='SHA256:' + base64.b64encode(hashlib.sha256(key.asbytes()).digest()).decode().rstrip('='))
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

    def preview(self, width=640, height=400):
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
                if not files_only and self.board.camera_count == 2:
                    script = ('for n in /sys/bus/iio/devices/iio:device*; do '
                              '[ "$(cat "$n/name" 2>/dev/null)" = ' + shlex.quote(self.board.imu_name) + ' ] '
                              '&& printf "/dev/%s\\n" "${n##*/}" && exit 0; done; exit 1')
                    imu = self.execute(['sh', '-c', script])
                    if not imu.startswith('/dev/iio:device') or '\n' in imu:
                        raise RuntimeError(f'没有找到 {self.board.imu_name.upper()} IMU')
                    arguments += ['--imu', imu]
                if not files_only:
                    arguments += ['--width', str(width), '--height', str(height)]
                # Dropbear's non-login PATH omits /sbin, where SDK devmem lives.
                environment = ['env', 'PATH=/usr/sbin:/usr/bin:/sbin:/bin']
                if self.board.camera_count == 2:
                    environment.append('TIDE_CAM_CONFIG_PATH=' + self.board.camera_settings)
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
        if nano and path != self._nano_capture_path(recording_id):
            raise ValueError('Nano 录制路径与编号不匹配')
        remote = PurePosixPath(path)
        data_dir = PurePosixPath(self.board.data_dir)
        if (not remote.is_absolute() or '..' in remote.parts or
                remote in (data_dir, data_dir / 'tide-configurator') or
                data_dir not in remote.parents):
            raise ValueError('录制目录不在可删除的设备数据区')
        with self.lock:
            if not self.client or not self.info.get('connected'):
                raise ValueError('请先连接录制所在的设备再删除')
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
                           'imu-source.yaml', 'imu.csv', 'metadata.yaml'}
                if nano:
                    allowed.update({'camera.conf', 'progress', 'progress.tmp'})
                entries = sftp.listdir_attr(str(remote))
                if any(entry.filename not in allowed or not stat.S_ISREG(entry.st_mode)
                       for entry in entries):
                    raise ValueError('录制目录包含未知文件，拒绝删除')
                for entry in entries:
                    sftp.remove(str(remote / entry.filename))
                sftp.rmdir(str(remote))
                if nano:
                    try:
                        sftp.remove(path + '.log')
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

    def start(self, kind, output, seconds):
        with self.lock:
            if self.board.id == 'tidesense_nano':
                return self._start_nano_capture(seconds)
            self.require_stereo()
            current = self.request({'command': 'status'})
            if current['state'] != 'preview':
                raise RuntimeError('录制器正在录制或保存，请等待完成')
            root = self.board.data_dir.rstrip('/') + '/tide-configurator'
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
                    output = root + '/calibration'
                    try:
                        entry = sftp.lstat(output)
                    except IOError:
                        entry = None
                    if entry:
                        if not stat.S_ISDIR(entry.st_mode):
                            raise RuntimeError('标定工作路径不是目录')
                        self._remove_owned(sftp, output)
                elif not output:
                    output = root + '/dataset-' + time.strftime('%Y%m%d-%H%M%S') + '-' + uuid.uuid4().hex[:6]
                else:
                    path = PurePosixPath(output)
                    if not path.is_absolute() or '..' in path.parts or str(path) in ('/', self.board.data_dir, root):
                        raise RuntimeError('请指定一个新的数据集目录')
                    output = str(path)
                    try:
                        sftp.lstat(output)
                    except IOError:
                        pass
                    else:
                        raise RuntimeError('数据集目录已存在，请指定新路径')
                response = self.request({'command': 'start', 'output': output, 'seconds': seconds, 'recording_id': uuid.uuid4().hex})
                return output, response
            finally:
                sftp.close()

    def _nano_capture_path(self, identifier):
        if not isinstance(identifier, str) or not re.fullmatch(r'[0-9a-f]{32}', identifier):
            raise ValueError('无效的 Nano 录制编号')
        mount = PurePosixPath(self.board.vio).parent.parent
        return str(mount / 'tide-configurator-nano' / ('capture-' + identifier))

    def _start_nano_capture(self, seconds):
        if self.nano_capture or self.vio_status()['state'] != 'stopped':
            raise ValueError('请先停止当前录制或 VIO')
        self._close_session()
        identifier = uuid.uuid4().hex
        folder = self._nano_capture_path(identifier)
        self._board_script('capture.sh', 'start', self.board.vio, folder, identifier,
                           seconds, self.board.camera_settings)
        self.nano_capture = (folder, identifier)
        return folder, dict(state='recording', recording_id=identifier, pairs=0, elapsed=0)

    def nano_capture_status(self):
        with self.lock:
            folder, identifier = self.nano_capture
            lines = self._board_script('capture.sh', 'status', self.board.vio, folder, identifier).splitlines()
            if lines[0] == 'recording':
                frames, elapsed = lines[1].split()
                return dict(state='recording', recording_id=identifier, pairs=int(frames), elapsed=float(elapsed))
            self.nano_capture = None
            if lines[0] == 'complete':
                frames, elapsed = lines[1].split()
                return dict(state='preview', recording_id=identifier, pairs=int(frames), elapsed=float(elapsed), complete=True)
            return dict(state='preview', recording_id=identifier, pairs=0, elapsed=0, complete=False,
                        error=lines[1] if len(lines) > 1 else 'Nano 录制进程已退出')

    def stop_recording(self):
        if self.board.id != 'tidesense_nano':
            return self.request({'command': 'stop'})
        with self.lock:
            if not self.nano_capture:
                raise ValueError('没有正在进行的 Nano 录制')
            folder, identifier = self.nano_capture
            self._board_script('capture.sh', 'stop', self.board.vio, folder, identifier)
            return {'ok': True}

    def _retrieve_nano(self, remote, local, progress, identifier):
        if remote != self._nano_capture_path(identifier):
            raise ValueError('Nano 录制路径与编号不匹配')
        sftp = self.client.open_sftp()
        try:
            sftp.get_channel().settimeout(60)
            entries = {item.filename: item for item in sftp.listdir_attr(remote)}
            names = {'frames.bin', 'imu.csv', 'metadata.yaml', 'camera-config.yaml', 'imu-source.yaml'}
            if 'camera.conf' in entries:
                names.add('camera.conf')
            if ('INCOMPLETE' in entries or not (names | {'COMPLETE'}) <= entries.keys() or
                    any(not stat.S_ISREG(entries[name].st_mode) for name in (names | {'COMPLETE'}))):
                raise ValueError('Nano 录制文件不完整')
            local.mkdir()
            (local / 'INCOMPLETE').touch()
            total = sum(entries[name].st_size for name in names)
            done = 0
            for name in sorted(names):
                sftp.get(f'{remote}/{name}', str(local / name),
                         callback=lambda got, _total: progress(done + got, total))
                size = (local / name).stat().st_size
                if size != entries[name].st_size:
                    raise RuntimeError('Nano 录制下载长度不一致')
                done += size
            if yaml.safe_load((local / 'camera-config.yaml').read_text()).get('recording_id') != identifier:
                raise RuntimeError('Nano 录制编号不匹配')
            (local / 'INCOMPLETE').rename(local / 'COMPLETE')
        finally:
            sftp.close()

    def retrieve(self, remote, local, progress, expected_id=None):
        if self.board.id == 'tidesense_nano':
            return self._retrieve_nano(remote, local, progress, expected_id)
        self.require_stereo()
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
