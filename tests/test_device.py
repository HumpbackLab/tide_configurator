from unittest.mock import MagicMock
from io import BytesIO
import errno
import socket
import stat
import threading
from types import SimpleNamespace

import paramiko
import pytest

from tide_configurator.device import Device


def test_ssh_exec_reply_has_a_deadline(tmp_path, monkeypatch):
    device = Device(tmp_path)
    client = device.client = MagicMock()
    transport = client.get_transport.return_value
    closed = threading.Event()
    transport.close.side_effect = closed.set

    def wait_for_lost_reply(*args, **kwargs):
        if not closed.wait(2):
            pytest.fail('SSH command is still waiting for the exec acknowledgement')
        raise paramiko.SSHException('Channel closed')

    client.exec_command.side_effect = wait_for_lost_reply
    deadline = device._ssh_deadline
    monkeypatch.setattr(device, '_ssh_deadline', lambda client: deadline(client, timeout=.05))
    with pytest.raises(TimeoutError, match='设备 SSH 响应超时'):
        device.execute(['settings'])
    transport.close.assert_called_once_with()


@pytest.mark.parametrize('cached,hashed,port', [
    (None, False, 22),
    ('matching', False, 22),
    ('matching', True, 2222),
    ('changed', False, 22),
    ('forgotten', True, 22),
])
def test_connect_uses_user_known_hosts(tmp_path, monkeypatch, cached, hashed, port):
    monkeypatch.setenv('HOME', str(tmp_path / 'home'))
    known_hosts = tmp_path / 'home' / '.ssh' / 'known_hosts'
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    host = 'device.example'
    lookup = host if port == 22 else f'[{host}]:{port}'
    key = paramiko.ECDSAKey.generate()
    old_key = paramiko.ECDSAKey.generate()
    # A stale private cache must not override the shared user cache.
    (workspace / 'known_hosts').write_text(f'{lookup} {old_key.get_name()} {old_key.get_base64()}\n')
    before = None
    if cached:
        known_hosts.parent.mkdir(parents=True)
        entries = paramiko.HostKeys()
        entries.add('other.example', old_key.get_name(), old_key)
        entries.add(paramiko.HostKeys.hash_host(lookup) if hashed else lookup,
                    key.get_name(), key if cached == 'matching' else old_key)
        entries.save(str(known_hosts))
        before = known_hosts.read_bytes()

    class PasswordServer(paramiko.ServerInterface):
        def check_auth_password(self, username, password):
            return paramiko.AUTH_SUCCESSFUL

    client_socket, server_socket = socket.socketpair()
    server = paramiko.Transport(server_socket)
    server.add_server_key(key)
    server.start_server(event=threading.Event(), server=PasswordServer())
    connect = paramiko.SSHClient.connect

    def connect_over_socket(client, *args, **kwargs):
        return connect(client, *args, sock=client_socket, **kwargs)

    monkeypatch.setattr(paramiko.SSHClient, 'connect', connect_over_socket)
    device = Device(workspace)
    if cached == 'forgotten':
        assert device.forget_host_key(host, port)
        before = known_hosts.read_bytes() + b'# shared with OpenSSH'
        known_hosts.write_bytes(before)
    device.execute = MagicMock(side_effect=[
        'test-kernel', 'aarch64', '/dev/root 100 10 90 10% /mnt/data',
    ])
    try:
        if cached == 'changed':
            with pytest.raises(paramiko.BadHostKeyException):
                device.connect(host, port, 'root', 'test-password')
            assert device.client is None
            assert known_hosts.read_bytes() == before
        else:
            assert device.connect(host, port, 'root', 'test-password')['connected']
            saved = paramiko.HostKeys(str(known_hosts))
            assert saved.check(lookup, key)
            if cached:
                assert saved.check('other.example', old_key)
                if cached == 'forgotten':
                    assert known_hosts.read_bytes().startswith(before + b'\n')
                else:
                    assert known_hosts.read_bytes() == before
            else:
                assert known_hosts.parent.stat().st_mode & 0o777 == 0o700
        assert old_key.get_base64() in (workspace / 'known_hosts').read_text()
    finally:
        if device.client:
            device.client.close()
        server.close()
        client_socket.close()
        server_socket.close()


@pytest.mark.parametrize('port', [22, 2222])
def test_forget_host_key_preserves_other_hosts_and_ports(tmp_path, monkeypatch, port):
    monkeypatch.setenv('HOME', str(tmp_path))
    path = tmp_path / '.ssh' / 'known_hosts'
    device = Device(tmp_path)
    host = 'device.example'
    assert not device.forget_host_key(host, port)
    assert not path.exists()
    path.parent.mkdir()
    target, other = host, f'[{host}]:2222'
    if port != 22:
        target, other = other, target
    key = paramiko.ECDSAKey.generate()
    entry = f'{key.get_name()} {key.get_base64()}'
    untouched = (f'# {target} is a comment\r\n@revoked {target} {entry}\n'
                 f'{other} {entry}\n{paramiko.HostKeys.hash_host(other)} {entry}\n')
    path.write_bytes((untouched + f'{target} {entry}\n{paramiko.HostKeys.hash_host(target)} {entry}\n'
                      f'  alias,{target},second\t{entry} comment\r\n').encode())
    path.chmod(0o600)
    assert device.forget_host_key(host, port)
    assert path.read_bytes() == (untouched + f'  alias,second\t{entry} comment\r\n').encode()
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert not device.forget_host_key(host, port)


@pytest.mark.parametrize('board_id', ['tidesense', 'tidesense_nano'])
def test_camera_settings_use_sftp_without_device_helper(tmp_path, board_id):
    device = Device(tmp_path, board_id)
    device.client = MagicMock()
    files = {}
    updated_recorder = False

    class RemoteUpload(BytesIO):
        def __init__(self, path):
            super().__init__()
            self.path = path

        def close(self):
            if not self.closed:
                files[self.path] = self.getvalue()
            super().close()

    def remote_open(path, mode='r'):
        if mode == 'wb':
            return RemoteUpload(path)
        if path not in files:
            raise FileNotFoundError(errno.ENOENT, 'No such file', path)
        return BytesIO(files[path])

    sftp = device.client.open_sftp.return_value
    sftp.open.side_effect = remote_open
    recorder_help = 'TIDE_CAM_CONFIG_PATH'

    def execute(args):
        if args == ['cat', '/proc/mounts']:
            return '/dev/mmcblk0p1 /mnt/sdcard vfat rw 0 0'
        if args == ['mountpoint', '-q', '/mnt/sdcard']:
            return ''
        if args == [device.recorder_path, '--help']:
            return recorder_help if updated_recorder else 'old recorder'
        if args[:2] == ['mkdir', '-p']:
            return ''
        if args[:2] == ['mv', '-f']:
            files[args[3]] = files.pop(args[2])
            return ''
        raise AssertionError(args)

    device.execute = execute
    assert device.camera_settings()['source'] == 'default'
    with pytest.raises(RuntimeError, match='版本过旧'):
        device.camera_settings_save(1200)
    updated_recorder = True
    assert device.camera_settings_save(1200)['exposure_max_us'] == 1200
    assert files[device.board.camera_settings] == b'exposure_max_us=1200\n'
    files[device.board.camera_settings] = b'# edited on device\nexposure_max_us = 700\n'
    assert device.camera_settings() == dict(
        exposure_max_us=700, left_inverted=False, right_inverted=False,
        source='file', path=device.board.camera_settings)
    if board_id == 'tidesense_nano':
        with pytest.raises(ValueError, match='10..50000'):
            device.camera_settings_save(9)
        with pytest.raises(ValueError, match='右目'):
            device.camera_settings_save(500, right_inverted=True)
        saved = device.camera_settings_save(10, left_inverted=True)
        assert saved['left_inverted'] and not saved['right_inverted']
        assert files[device.board.camera_settings] == (
            b'# edited on device\nexposure_max_us=10\nleft_inverted=1\n')
        assert not device.camera_settings_save(500, left_inverted=False)['left_inverted']
        assert files[device.board.camera_settings] == b'# edited on device\nexposure_max_us=500\n'
        return
    with pytest.raises(RuntimeError, match='版本过旧'):
        device.camera_settings_save(1200, left_inverted=True)
    recorder_help += ' left_inverted right_inverted'
    files[device.board.camera_settings] += b'gyro_filter_mode=osr4\n'
    device.remote = '/tmp/active-preview'
    saved = device.camera_settings_save(1200, left_inverted=False, right_inverted=True)
    assert (saved['left_inverted'], saved['right_inverted']) == (False, True)
    assert files[device.board.camera_settings] == (
        b'# edited on device\ngyro_filter_mode=osr4\nexposure_max_us=1200\nright_inverted=1\n')
    assert device.camera_settings_save(1500)['right_inverted'] is True
    saved = device.camera_settings_save(1500, left_inverted=True, right_inverted=False)
    assert (saved['left_inverted'], saved['right_inverted']) == (True, False)
    assert device.camera_settings_save(1500, left_inverted=False)['left_inverted'] is False
    files[device.board.camera_settings] = b'exposure_max_us=0\n'
    with pytest.raises(RuntimeError, match='设置文件无效'):
        device.camera_settings()


def test_nano_camera_settings_never_write_to_unmounted_sd(tmp_path):
    device = Device(tmp_path, 'tidesense_nano')
    device.client = MagicMock()
    device.execute = MagicMock(return_value='tmpfs /run tmpfs rw 0 0')
    with pytest.raises(RuntimeError, match='请先挂载 Nano 的 SD 卡'):
        device.camera_settings_save(500)
    device.execute.assert_called_once_with(['cat', '/proc/mounts'])
    device.client.open_sftp.assert_not_called()


@pytest.mark.parametrize('board_id', ['tidesense', 'tidesense_nano'])
def test_reboot_reconnects_and_waits_for_new_boot_id(tmp_path, monkeypatch, board_id):
    device = Device(tmp_path, board_id)
    connection = device._connection = (device.board.default_host, 22, 'root', '', board_id)
    old_client = device.client = MagicMock()
    old_client.get_transport.return_value.is_active.side_effect = [True, False]
    new_client = MagicMock()
    device.execute = MagicMock(side_effect=['old-boot', '', 'old-boot', 'new-boot'])

    def reconnect(*args):
        assert args == connection
        device.client, device._connection = new_client, connection
        device.info = {'connected': True}

    device.connect = MagicMock(side_effect=reconnect)
    monkeypatch.setattr('tide_configurator.device.time.sleep', lambda _: None)
    device.reboot()

    boot_id_path = ['cat', '/proc/sys/kernel/random/boot_id']
    commands = [call.args[0] for call in device.execute.call_args_list]
    assert commands[0] == commands[2] == commands[3] == boot_id_path
    assert commands[1][:2] == ['sh', '-c'] and 'exec reboot' in commands[1][2]
    old_client.close.assert_called_once()
    device.connect.assert_called_once_with(*connection)


def test_existing_workspace_gets_missing_owner_marker(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.remote = '/tmp/session'
    device.info = {'connected': True, 'host': '192.168.123.99'}
    files = {}

    class RemoteUpload(BytesIO):
        def __init__(self, path):
            super().__init__()
            self.path = path

        def write(self, data):
            return super().write(data.encode() if isinstance(data, str) else data)

        def close(self):
            if not self.closed:
                files[self.path] = self.getvalue()
            super().close()

    def remote_open(path, mode='r'):
        if mode in ('w', 'wb'):
            return RemoteUpload(path)
        if path not in files:
            raise FileNotFoundError(errno.ENOENT, 'No such file', path)
        return BytesIO(files[path])

    sftp = device.client.open_sftp.return_value
    sftp.open.side_effect = remote_open
    sftp.lstat.side_effect = lambda path: (
        SimpleNamespace(st_mode=stat.S_IFDIR | 0o700)
        if path == '/mnt/data/tide-configurator'
        else (_ for _ in ()).throw(FileNotFoundError(errno.ENOENT, 'No such file', path)))
    device.request = MagicMock(side_effect=[
        {'state': 'preview'},
        {'state': 'recording', 'recording_id': 'a' * 32},
    ])

    output, response = device.start('dataset', '/mnt/data/capture', 0)

    assert output == '/mnt/data/capture'
    assert response['state'] == 'recording'
    assert files['/mnt/data/tide-configurator/.owner'] == b'TideConfigurator\n'


def test_failed_camera_start_is_cleaned_up_and_can_retry(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.info = {'connected': True, 'host': '192.168.123.99'}
    daemon = device.client.get_transport.return_value.open_session.return_value
    daemon.exit_status_ready.return_value = True
    sftp = device.client.open_sftp.return_value
    log = b'Session error: Camera is in use or /run is not writable\n'
    sftp.open.return_value.__enter__.return_value.read.return_value = log
    sftp.stat.return_value.st_size = len(log)
    sftp.listdir_attr.return_value = []
    device.execute = lambda args: '/dev/iio:device0' if args[0] == 'sh' else log.decode()
    device.request = MagicMock(side_effect=RuntimeError('connection closed'))
    with pytest.raises(RuntimeError, match='相机正被其他采集程序占用'):
        device.preview()
    assert device.remote is None and device.daemon is None
    assert (tmp_path / 'device-last.log').read_bytes() == log
    sftp.rmdir.assert_called_once()
    sftp.put.assert_not_called()
    device.client.close.assert_not_called()
    # The failure must not poison the connected device or prevent a fresh start.
    device.request = MagicMock(return_value={'state': 'preview', 'preview_port': 8123})
    assert device.preview() == {'state': 'preview', 'preview_port': 8123}
    assert device.preview_url.startswith('http://192.168.123.99:8123/')
    assert device.preview_url.endswith('/stream.mjpg')
    assert device.remote is not None


def test_nano_connects_without_a_preview_service(tmp_path, monkeypatch):
    client = MagicMock()
    client.get_transport.return_value.get_remote_server_key.return_value.asbytes.return_value = b'host-key'
    monkeypatch.setattr(paramiko, 'SSHClient', lambda: client)
    monkeypatch.setattr('pathlib.Path.home', lambda: tmp_path)
    device = Device(tmp_path)
    device.execute = MagicMock(side_effect=[
        '5.10.221', 'armv7l', '/dev/mmcblk0p1 /mnt/sdcard vfat rw 0 0',
        '/dev/mmcblk0p1 8192 4096 4096 50% /mnt/sdcard',
        'accelerometer\ngyroscope',
    ])

    info = device.connect('192.168.123.98', 22, 'root', 'test', 'tidesense_nano')

    assert info['connected'] and info['board'] == 'tidesense_nano'
    assert info['camera_count'] == 1 and info['free_bytes'] == 4096 * 1024
    assert info['nano'] == dict(preview_service=False, sensor_bound=False, accelerometer=True, gyroscope=True)
    disk_command, = device.execute.call_args_list[3].args
    assert disk_command[-1] == '/mnt/sdcard' and 'mountpoint' in disk_command[2]


def test_nano_missing_sd_card_does_not_report_nor_space(tmp_path):
    device = Device(tmp_path, 'tidesense_nano')
    device.info = {'connected': True, 'free_bytes': 1234}
    device.execute = MagicMock(side_effect=['preview_service', ''])
    assert device.nano_status()['preview_service']
    assert device.info['free_bytes'] is None
    device.execute.side_effect = ['preview_service', '/dev/mmcblk0p1 /media/card vfat rw 0 0',
                                  '/dev/mmcblk0p1 8192 4096 4096 50% /media/card']
    device.nano_status()
    assert device.execute.call_args.args[0][-1] == '/media/card'
    assert device.info['free_bytes'] == 4096 * 1024


@pytest.mark.parametrize(('mount_entry', 'mount'), [
    ('/mnt/sdcard', '/mnt/sdcard'),
    ('/run/tidesense-openvins-sd', '/run/tidesense-openvins-sd'),
    (r'/media/Nano\040SD', '/media/Nano SD'),
])
def test_nano_capture_uses_the_mounted_card_for_all_commands(tmp_path, mount_entry, mount):
    device = Device(tmp_path, 'tidesense_nano')
    device.execute = MagicMock(return_value=f'/dev/mmcblk0p1 {mount_entry} vfat rw 0 0')
    device.client = MagicMock()
    sftp = device.client.open_sftp.return_value
    sftp.lstat.side_effect = FileNotFoundError(errno.ENOENT, 'missing')
    marker = sftp.open.return_value.__enter__.return_value
    marker.read.return_value = b'TideConfigurator\n'
    device.preview_url = '/api/preview/stream.mjpg?session=new'
    device.request = MagicMock(side_effect=[{'state': 'preview'}, {'state': 'preparing'}, {'ok': True}])

    folder, capture = device.start('calibration', None, 5)
    assert capture['state'] == 'preparing'
    command, = device.request.call_args.args
    assert folder == f"{mount}/tide-configurator/calibration-{command['recording_id']}"
    assert command == dict(command='start', output=folder, seconds=5, recording_id=command['recording_id'])
    assert len(command['recording_id']) == 32
    device.request.side_effect = [{'state': 'preview'}, {'state': 'preparing'}, {'ok': True}]
    next_folder, _ = device.start('calibration', None, 5)
    assert next_folder != folder
    sftp.remove.assert_not_called()
    sftp.rmdir.assert_not_called()
    assert device.stop_recording()['ok']
    device.request.assert_called_with({'command': 'stop'})
    assert device.preview_url == '/api/preview/stream.mjpg?session=new'


def test_nano_capture_requires_a_mounted_sd_device(tmp_path):
    device = Device(tmp_path, 'tidesense_nano')
    device.execute = MagicMock(return_value='tmpfs /run tmpfs rw 0 0\n/dev/root / jffs2 rw 0 0')
    device.request = MagicMock()

    with pytest.raises(RuntimeError, match='请先挂载 Nano 的 SD 卡'):
        device.start('calibration', None, 5)

    device.request.assert_not_called()


@pytest.mark.parametrize('mount', ['/mnt/sdcard', '/media/card'])
def test_nano_launches_single_preview_without_an_imu_device(tmp_path, mount):
    device = Device(tmp_path, 'tidesense_nano')
    device.client = MagicMock()
    device.info = {'connected': True, 'host': '192.168.123.98'}
    device.execute = MagicMock(return_value=f'/dev/mmcblk0p1 {mount} vfat rw 0 0')
    device.request = MagicMock(return_value={'state': 'preview', 'preview_port': 8123})

    device.preview(1280, 800)

    device.execute.assert_any_call(['test', '-x', device.recorder_path])
    snapshot = device.remote + '/camera.conf'
    assert device.execute.call_args.args[0][-2:] == [f'{mount}/openvins/config/camera.conf', snapshot]
    daemon = device.client.get_transport.return_value.open_session.return_value
    command = daemon.exec_command.call_args.args[0]
    assert 'TIDE_CAM_CONFIG_PATH=' + snapshot in command
    assert '/usr/bin/tidesense_record --session' in command
    assert '--width 1280 --height 800' in command
    assert '--imu' not in command
    device.execute.assert_any_call(['cat', '/proc/mounts'])
    assert device.preview_url == '/api/preview/stream.mjpg?session=' + device.http_token
    assert device.http_base.startswith('http://192.168.123.98:8123/')


def test_stereo_recorder_discovers_imu_without_configurator_probing(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.info = {'connected': True, 'host': '192.168.123.99'}
    device.execute = MagicMock()
    device.request = MagicMock(return_value={'state': 'preview', 'preview_port': 8123})
    device.preview()
    device.execute.assert_called_once_with(['test', '-x', device.recorder_path])
    command = device.daemon.exec_command.call_args.args[0]
    assert '--session' in command and '--imu' not in command and '--width' not in command


def test_missing_device_recorder_does_not_create_session(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.execute = MagicMock(side_effect=RuntimeError('missing'))
    with pytest.raises(RuntimeError, match='设备上没有可执行录制器'):
        device.preview()
    device.client.open_sftp.assert_not_called()
    assert device.remote is None


def test_native_recording_failure_is_not_reported_as_a_transport_error(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.remote = '/tmp/session'
    log = ('INCOMPLETE pairs=176\nSession error: Recording queue full: '
           'compression/write throughput cannot sustain capture; dataset INCOMPLETE')
    device.execute = lambda args: log
    reason, failed = device.failure('录制器连接已关闭')
    assert failed and '写入队列已满' in reason and '数据不完整' in reason
    assert (tmp_path / 'device-last.log').read_text() == log + '\n'


def test_missing_native_failure_keeps_transport_error(tmp_path):
    device = Device(tmp_path)
    assert device.failure('network lost') == ('network lost', False)


def test_waits_for_final_log_after_control_socket_closes(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.remote = '/tmp/session'
    device.daemon = MagicMock()
    exited = threading.Event()
    device.daemon.exit_status_ready.side_effect = exited.is_set
    device.execute = lambda args: 'Session error: Recording queue full' if exited.is_set() else ''
    timer = threading.Timer(.02, exited.set)
    timer.start()
    try:
        reason, failed = device.failure('录制器连接已关闭')
        assert failed and '写入队列已满' in reason
    finally:
        timer.join()


def test_control_channel_transfers_json_only_and_reuses_one_relay(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.remote = '/tmp/session'
    channel = device.client.get_transport.return_value.open_session.return_value
    channel.closed = False
    reader = channel.makefile.return_value
    reader.readline.return_value = b'{"ok":true,"state":"preview","preview_port":8080}\n'
    assert device.request({'command': 'status'})['preview_port'] == 8080
    assert device.request({'command': 'stop'})['state'] == 'preview'
    channel.exec_command.assert_called_once_with(device.recorder_path + ' --relay /tmp/session/control.sock')
    reader.read.assert_not_called()
    assert channel.sendall.call_count == 2


def test_http_preview_address_is_session_scoped_and_cleared_on_release(tmp_path):
    device = Device(tmp_path)
    device.info = {'connected': True, 'host': '192.168.123.99'}
    device.http_token = 'a'*32
    device._preview_info({'preview_port': 12345})
    assert device.preview_url == 'http://192.168.123.99:12345/' + 'a'*32 + '/stream.mjpg'
    device._release_session()
    assert device.preview_url is None and device.http_token is None
    with pytest.raises(RuntimeError, match='HTTP'):
        device._preview_info({'preview_port': 0})
