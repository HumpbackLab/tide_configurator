import asyncio
import io
import hashlib
import json
from pathlib import Path
import struct
import subprocess
import tarfile
import time
from unittest.mock import AsyncMock, MagicMock
from types import SimpleNamespace

from fastapi import WebSocketDisconnect
from fastapi.testclient import TestClient
import pytest

from tide_configurator.app import create_app
from tide_configurator.boards import load_board
from tide_configurator.device import Device
from tide_configurator.ros import RosTelemetry
from tide_configurator.vio import validate_package


ROOT = 'schurvins-gcc11-native-dds'


def test_stopped_vio_surfaces_the_last_program_error(tmp_path):
    device = Device(tmp_path)
    device._board_script = lambda *args: 'stopped'
    device.execute = lambda args: 'startup\nError: IMU sample timing gap reaches 15ms limit\n'
    assert device.vio_status()['last_error'] == 'IMU sample timing gap reaches 15ms limit'


def test_vio_status_reports_device_configuration_hash(tmp_path):
    device = Device(tmp_path)
    digest = 'ab' * 32
    device._board_script = lambda *args: 'stopped'
    device.execute = lambda args: f'{digest}  {device.board.vio_config}'
    assert device.vio_status()['config_sha256'] == digest
    device.execute = lambda args: (_ for _ in ()).throw(RuntimeError('No such file'))
    assert device.vio_status()['config_sha256'] is None


def archive(entries):
    output = io.BytesIO()
    with tarfile.open(fileobj=output, mode='w') as tar:
        for name, data in entries.items():
            item = tarfile.TarInfo(name)
            item.size = len(data)
            tar.addfile(item, io.BytesIO(data))
    return output.getvalue()


def release():
    elf = bytearray(64)
    elf[:6] = b'\x7fELF\x02\x01'
    struct.pack_into('<H', elf, 18, 183)
    return {f'{ROOT}/run.sh': b'#!/bin/sh\n',
            f'{ROOT}/bin/schurvins_stereo': bytes(elf),
            f'{ROOT}/schurvins.yaml': b'cameras: []\n',
            f'{ROOT}/SHA256SUMS': b''}


def test_package_must_match_board_and_reject_unsafe_entries(tmp_path):
    path = tmp_path / 'release.tar'
    path.write_bytes(archive(release()))
    assert validate_package(path, load_board('tidesense')) == 'tar'
    for name in ('wrong-board/run.sh', f'{ROOT}/../escape', '/absolute', f'{ROOT}/./duplicate'):
        bad = release()
        bad[name] = b'x'
        path.write_bytes(archive(bad))
        with pytest.raises(ValueError, match='不安全|不属于'):
            validate_package(path, load_board('tidesense'))
    bad = release()
    bad[f'{ROOT}/bin/schurvins_stereo'] = b'host program'
    path.write_bytes(archive(bad))
    with pytest.raises(ValueError, match='AArch64'):
        validate_package(path, load_board('tidesense'))


def test_nano_release_requires_armv7_camera_ros2_and_calibration(tmp_path):
    payload = {f'openvins/{name}': b'' for name in (
        'run-board.sh', 'config/estimator_config.yaml', 'config/kalibr_imu_chain.yaml',
        'config/kalibr_imucam_chain.yaml', 'live/bin/openvins-camera-worker',
        'live/libexec/tidesense-nano/load-mpp', 'live/share/tidesense-nano/ov9281-1280x800.regs',
        'ros2/run-publisher.sh', 'ros2/pose-publisher', 'ros2/lib/ld-linux-armhf.so.3', 'SHA256SUMS')}
    program = 'openvins/bin/openvins_mono_fp32_live'
    elf = bytearray(64)
    elf[:6] = b'\x7fELF\x01\x01'
    struct.pack_into('<H', elf, 18, 40)
    for name in (program, 'openvins/live/bin/openvins-camera-worker',
                 'openvins/ros2/pose-publisher', 'openvins/ros2/lib/ld-linux-armhf.so.3'):
        payload[name] = bytes(elf)
    path = tmp_path / 'release.tar'
    path.write_bytes(archive(payload))
    assert validate_package(path, load_board('tidesense_nano')) == 'tar'
    payload[program] = release()[f'{ROOT}/bin/schurvins_stereo']
    path.write_bytes(archive(payload))
    with pytest.raises(ValueError, match='ARMv7'):
        validate_package(path, load_board('tidesense_nano'))
    del payload['openvins/config/kalibr_imucam_chain.yaml']
    path.write_bytes(archive(payload))
    with pytest.raises(ValueError, match='缺少'):
        validate_package(path, load_board('tidesense_nano'))


def test_upload_and_vio_controls_are_separate_from_recording(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.device.info = {'connected': True, 'host': 'device'}
        state.device.vio_status = lambda: {'state': 'stopped'}
        calls = []
        def deploy(path, progress):
            calls.append(path.read_bytes())
            progress('device_upload', path.stat().st_size, path.stat().st_size)
            return {'path': '/mnt/data/schurvins-gcc11-native-dds', 'backup': '/mnt/data/backup'}
        state.device.vio_deploy = deploy
        body = archive(release())
        response = client.post('/api/vio/deploy', content=body,
                               headers={'Content-Type': 'application/octet-stream'})
        assert response.status_code == 200, response.text
        assert calls == [body]
        assert state.vio_transfer['status'] == 'complete'
        assert not list(state.workspace.glob('.vio-upload-*'))
        assert client.post('/api/vio/deploy', content=b'bad').status_code == 400
        assert not list(state.workspace.glob('.vio-upload-*'))
        state.device.close_session = MagicMock()
        state.device.startup_settings = lambda: {'vio_output': 'pose'}
        state.device.vio_start = lambda options=None: {'state': 'running', 'pid': 42}
        state.device.vio_stop = lambda: {'state': 'stopped'}
        state.ros.start = AsyncMock()
        state.ros.stop = AsyncMock()
        state.recorder = {'state': 'preview'}
        assert client.post('/api/vio/start').json()['pid'] == 42
        state.device.close_session.assert_called_once()
        assert state.recorder is None
        assert client.post('/api/vio/stop').json()['state'] == 'stopped'


def test_vio_starts_when_host_ros_is_unavailable(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.device.info = {'connected': True, 'host': 'device'}
        state.device.close_session = MagicMock()
        state.device.startup_settings = lambda: {'vio_output': 'pose'}
        state.device.vio_start = MagicMock(return_value={'state': 'running', 'pid': 42})
        state.ros.start = AsyncMock(side_effect=RuntimeError('ROS 2 unavailable'))
        state.ros.stop = AsyncMock()

        response = client.post('/api/vio/start')

        assert response.status_code == 200, response.text
        assert response.json() == {'state': 'running', 'pid': 42}
        state.device.vio_start.assert_called_once_with(None)
        snapshot = client.get('/api/state').json()
        assert snapshot['vio']['state'] == 'running'
        assert not snapshot['ros']['connected']
        assert snapshot['ros']['error'] == 'ROS 2 unavailable'


def pose(stamp, x, frame='odom'):
    return SimpleNamespace(
        header=SimpleNamespace(frame_id=frame, stamp=SimpleNamespace(sec=stamp, nanosec=0)),
        pose=SimpleNamespace(
            position=SimpleNamespace(x=x, y=0.0, z=0.0),
            orientation=SimpleNamespace(x=0.0, y=0.0, z=0.0, w=1.0)))


def test_ros_trajectory_websocket_tracks_segments_and_resets(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.on_pose(pose(1, 0.0))
        state.on_pose(pose(2, 1.0))
        with client.websocket_connect('/api/vio/trajectory') as socket:
            initial = socket.receive_json()
            assert initial['reset'] and len(initial['points']) == 2
            assert client.get('/api/vio/trajectory/download').status_code == 200
            state.on_tracking(False)
            state.on_pose(pose(3, 2.0))
            update = socket.receive_json()
            assert update['points'][0]['segment'] == 1
            first_file = state.trajectory_path
            state.on_pose(pose(1, 0.0))  # Timestamp went backwards: new VIO session.
            for _ in range(3):
                reset = socket.receive_json()
                if reset['reset']:
                    break
            assert reset['reset'] and len(reset['points']) == 1
            assert len(first_file.read_text().splitlines()) == 3


def test_vio_status_starts_ros_when_external_vio_appears(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.device.info = {'connected': True}
        state.vio = {'state': 'stopped'}
        state.device.vio_status = MagicMock(return_value={'state': 'external', 'pid': 42})
        state.ros.start = AsyncMock()
        for _ in range(2):
            assert client.get('/api/vio/status').json()['state'] == 'external'
        state.ros.start.assert_awaited_once_with(state.device)


@pytest.mark.parametrize('status', ['running', 'external'])
def test_vio_images_streams_latest_jpeg_per_camera(tmp_path, monkeypatch, status):
    monkeypatch.setattr(RosTelemetry, 'running', True)
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.vio = {'state': status}
        ros = state.ros
        ros._on_image(0, SimpleNamespace(format='jpeg', data=b'old'))
        ros._on_image(0, SimpleNamespace(format='jpeg', data=b'left'))
        ros._on_image(1, SimpleNamespace(format='jpeg', data=b'right'))
        ros._on_image(1, SimpleNamespace(format='png', data=b'ignored'))
        with client.websocket_connect('/api/vio/images') as socket:
            assert socket.receive_bytes() == b'\x00left'
            assert socket.receive_bytes() == b'\x01right'
            assert ros.image_viewers == 1
            ros._on_image(1, SimpleNamespace(format='jpeg', data=b'next'))
            assert socket.receive_bytes() == b'\x01next'
            state.vio = {'state': 'stopped'}
            with pytest.raises(WebSocketDisconnect):
                socket.receive_bytes()
        assert ros.image_viewers == 0


def test_vio_images_skips_stale_frames_and_rejects_remote_origins(tmp_path, monkeypatch):
    monkeypatch.setattr(RosTelemetry, 'running', True)
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.vio = {'state': 'running'}
        with pytest.raises(WebSocketDisconnect):
            with client.websocket_connect('/api/vio/images', headers={'origin': 'https://example.com'}):
                pytest.fail('remote origin accepted')
        state.ros.images[0] = (time.monotonic() - 10, b'stale')
        state.ros._on_image(1, SimpleNamespace(format='jpeg', data=b'right'))
        with client.websocket_connect('/api/vio/images') as socket:
            assert socket.receive_bytes() == b'\x01right'
        assert state.ros.image_viewers == 0


def test_trajectory_keeps_and_streams_more_than_3000_ros_poses(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        for stamp in range(3205):
            state.on_pose(pose(stamp, float(stamp)))
        assert state.pose_seq == 3205
        assert len(state.trajectory_path.read_text().splitlines()) == 3205
        response = client.get('/api/vio/trajectory/download')
        assert response.status_code == 200
        assert len(response.content.splitlines()) == 3205
        with client.websocket_connect('/api/vio/trajectory') as socket:
            received = []
            while len(received) < 3205:
                packet = socket.receive_json()
                received.extend(packet['points'])
            assert [received[0]['seq'], received[-1]['seq']] == [1, 3205]


def test_device_cpu_counters_are_read_from_proc_stat(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.execute = lambda args: 'cpu  10 0 20 60 10 0 0 0 0 0\ncpu0 10 0 20 60 10\n'
    assert device.cpu_counters() == (100, 70)


def test_vio_start_uses_ssh_addresses_host_ros_domain_and_jpeg_quality(tmp_path, monkeypatch):
    device = Device(tmp_path)
    device.client = MagicMock()
    connection = device.client.get_transport.return_value.sock
    connection.getsockname.return_value = ('192.168.42.5', 43210)
    connection.getpeername.return_value = ('192.168.42.99', 22)
    monkeypatch.setenv('ROS_DOMAIN_ID', '37')
    device.vio_status = MagicMock(side_effect=[{'state': 'stopped'}, {'state': 'running'}])
    device._startup = MagicMock(return_value='{}')
    assert device.vio_start({'jpeg_quality': 49})['state'] == 'running'
    assert device._startup.call_args_list[0].args == ('settings',)
    assert device._startup.call_args_list[1].args == (
        'configure-vio', 'pose_images', '192.168.42.99', '192.168.42.5', '37', '49', '')
    device._startup.assert_called_with('start-vio')
    device._startup.reset_mock()
    device.vio_status = MagicMock(side_effect=[{'state': 'stopped'}, {'state': 'running'}])
    assert device.vio_start()['state'] == 'running'
    device._startup.assert_called_once_with('start-vio')


@pytest.mark.parametrize('frame', ['frd', 'flu'])
def test_vio_partial_update_keeps_saved_mount_for_next_start(tmp_path, frame):
    device = Device(tmp_path)
    device.ros_addresses = lambda: ('192.168.123.1', '192.168.123.99')
    device.execute = MagicMock(return_value='output_frame')
    saved = dict(enabled=False, output_frame=frame, mount_rpy_deg=[12.5, -90, 0])
    device._startup = MagicMock(return_value=json.dumps(dict(mavlink=saved)))
    device.vio_status = MagicMock(side_effect=[{'state': 'stopped'}, {'state': 'running'}])
    device.vio_start({'jpeg_quality': 49})
    read, write, start = device._startup.call_args_list
    assert read.args == ('settings',) and start.args == ('start-vio',)
    assert write.args[:2] == ('configure-vio', 'pose_images')
    assert json.loads(write.args[-1]) == saved


def test_vio_start_rejects_invalid_jpeg_quality(tmp_path):
    device = Device(tmp_path)
    for value in (-1, 50, 100, True, 1.5):
        with pytest.raises(ValueError, match='JPEG'):
            device.vio_settings_save(value)


def test_vio_start_api_controls_stereo_jpeg_publishing(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.device.info = {'connected': True, 'host': 'device'}
        state.device.close_session = MagicMock()
        state.device.startup_settings = lambda: {'vio_output': 'pose'}
        state.device.vio_start = MagicMock(return_value={'state': 'running', 'pid': 42})
        state.ros.start = AsyncMock()
        state.ros.stop = AsyncMock()

        assert client.post('/api/vio/start', json={'images': True}).json()['pid'] == 42
        state.device.vio_start.assert_called_once_with(dict(jpeg_quality=49, ros=True, mavlink=None, output_frame=None, mount_rpy_deg=None))

        state.device.vio_start.reset_mock()
        assert client.post('/api/vio/start', json={'images': False, 'jpeg_quality': 80}).json()['pid'] == 42
        state.device.vio_start.assert_called_once_with(dict(jpeg_quality=0, ros=True, mavlink=None, output_frame=None, mount_rpy_deg=None))

        state.device.vio_start.reset_mock()
        assert client.post('/api/vio/start').json()['pid'] == 42
        state.device.vio_start.assert_called_once_with(None)

        assert client.post('/api/vio/start', json={'images': True, 'jpeg_quality': 100}).status_code == 422


def test_ros_discovery_updates_after_reconnecting_to_another_device(tmp_path, monkeypatch):
    import os
    from xml.etree.ElementTree import fromstring

    monkeypatch.delenv('CYCLONEDDS_URI', raising=False)
    monkeypatch.delenv('RMW_IMPLEMENTATION', raising=False)
    telemetry = RosTelemetry(tmp_path, lambda msg: None, lambda msg: None)
    device = MagicMock()
    device.board.camera_count = 2
    device.ros_addresses.return_value = ('192.168.42.5', '192.168.42.99')
    def subscribe(loop):
        telemetry.ready.set()
        telemetry.stop_event.wait()
    telemetry._subscribe = subscribe

    async def check():
        await telemetry.start(device)
        try:
            xml = fromstring(os.environ['CYCLONEDDS_URI'])
            assert xml.find('.//NetworkInterface').get('address') == '192.168.42.5'
            assert xml.findtext('.//AllowMulticast') == 'spdp'
            assert xml.find('.//Peers') is None
            assert xml.find('.//ParticipantIndex').text == 'auto'
        finally:
            await telemetry.stop()
        device.ros_addresses.return_value = ('10.0.0.2', '10.0.0.99')
        await telemetry.start(device)
        try:
            xml = fromstring(os.environ['CYCLONEDDS_URI'])
            assert xml.find('.//NetworkInterface').get('address') == '10.0.0.2'
            assert xml.find('.//Peers') is None
        finally:
            await telemetry.stop()
        device.board.camera_count = 1
        await telemetry.start(device)
        try:
            xml = fromstring(os.environ['CYCLONEDDS_URI'])
            assert xml.findtext('.//AllowMulticast') == 'false'
            assert xml.find('.//Peer').get('Address') == '10.0.0.99'
        finally:
            await telemetry.stop()
        device.board.camera_count = 2
        device.ros_addresses.reset_mock()
        monkeypatch.setenv('CYCLONEDDS_URI', 'file:///custom.xml')
        await telemetry.start(device)
        try:
            assert os.environ['CYCLONEDDS_URI'] == 'file:///custom.xml'
            device.ros_addresses.assert_not_called()
        finally:
            await telemetry.stop()

    asyncio.run(check())


def test_apply_requires_completed_calibration_and_stopped_vio(tmp_path):
    identifier = 'a' * 32
    folder = tmp_path / 'workspace/jobs' / identifier
    result = folder / 'result'
    result.mkdir(parents=True)
    (folder / 'job.json').write_text(json.dumps({'id': identifier, 'status': 'complete',
                                                  'created': '2026-01-01'}))
    config = result / 'schurvins.yaml'
    config.write_text('cameras: [{}, {}]\nimu_params: {}\n')
    (result / 'COMPLETE').touch()
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        endpoint = f'/api/calibrations/{identifier}/apply'
        assert client.post(endpoint).status_code == 400
        state.device.info = {'connected': True}
        state.device.vio_status = lambda: {'state': 'running'}
        assert client.post(endpoint).status_code == 400
        current = {'sha256': '0' * 64}
        digest = hashlib.sha256(config.read_bytes()).hexdigest()
        state.device.vio_status = lambda: {'state': 'stopped', 'config_sha256': current['sha256']}
        def apply(path):
            current['sha256'] = digest
            return {'path': '/mnt/data/vio/schurvins.yaml', 'backup': '/mnt/data/vio/old',
                    'sha256': digest}
        state.device.vio_apply = MagicMock(side_effect=apply)
        response = client.post(endpoint)
        assert response.status_code == 200, response.text
        assert response.json()['job_id'] == identifier
        state.device.vio_apply.assert_called_once_with(config)
        snapshot = client.get('/api/state').json()
        assert snapshot['jobs'][0]['config_sha256'] == snapshot['vio']['config_sha256'] == digest
        (result / 'COMPLETE').unlink()
        assert client.post(endpoint).status_code == 400
        assert state.device.vio_apply.call_count == 1


def test_apply_script_backs_up_and_updates_manifest(tmp_path):
    script = Path(__file__).parents[1] / 'boards/tidesense/vio-apply.sh'
    target = tmp_path / 'schurvins.yaml'
    staged = tmp_path / '.schurvins.yaml.upload.tmp'
    other = tmp_path / 'bin'
    target.write_text('old calibration\n')
    other.write_text('program')
    manifest = tmp_path / 'SHA256SUMS'
    def checksum(path):
        return hashlib.sha256(path.read_bytes()).hexdigest()
    manifest.write_text(f'{checksum(target)}  schurvins.yaml\n{checksum(other)}  bin\n')
    staged.write_text('new calibration\n')
    bad = subprocess.run(['sh', str(script), str(target), str(staged), '0' * 64],
                         capture_output=True, text=True)
    assert bad.returncode != 0
    assert target.read_text() == 'old calibration\n'
    applied = subprocess.run(['sh', str(script), str(target), str(staged), checksum(staged)],
                             capture_output=True, text=True)
    assert applied.returncode == 0, applied.stderr
    assert target.read_text() == 'new calibration\n'
    backup = Path(next(line.removeprefix('backup ') for line in applied.stdout.splitlines()
                       if line.startswith('backup ')))
    assert backup.read_text() == 'old calibration\n'
    assert not staged.exists()
    verified = subprocess.run(['sha256sum', '-c', 'SHA256SUMS'], cwd=tmp_path,
                              capture_output=True, text=True)
    assert verified.returncode == 0, verified.stdout + verified.stderr


@pytest.mark.parametrize('ros,images,mode', [(False, False, 'off'), (True, False, 'pose'), (True, True, 'pose_images')])
@pytest.mark.parametrize('serial', [False, True])
@pytest.mark.parametrize('frame', ['frd', 'flu'])
def test_vio_output_combinations(tmp_path, monkeypatch, ros, images, mode, serial, frame):
    with TestClient(create_app(tmp_path)) as client:
        state = client.app.state.console
        device = state.device
        device.info = {'connected': True, 'host': 'device'}
        device.close_session = MagicMock()
        device.ros_addresses = MagicMock(return_value=('127.0.0.1', '127.0.0.1'))
        monkeypatch.setenv('ROS_DOMAIN_ID', '1' if ros else 'invalid')
        state.ros.start = AsyncMock()
        state.ros.stop = AsyncMock()
        device.execute = MagicMock(return_value='output_frame')
        mav = {'baud': 460800, 'system_id': 17} if serial else None
        config = dict(mav or {}, enabled=serial, output_frame=frame, mount_rpy_deg=[0, -90, 0])
        running = 'running 42\nSCHUR_ROS=%d\nSCHUR_JPEG_QUALITY=%d\nTIDE_VIO_MAVLINK=%s' % (
            ros, 49 if images else 0, json.dumps(config))
        device._board_script = MagicMock(side_effect=['stopped', running, running])
        device._startup = MagicMock(return_value=json.dumps({'mavlink': config}))
        outputs = dict(ros=ros, images=images, mavlink=mav, output_frame=frame, mount_rpy_deg=[0, -90, 0])
        saved = client.post('/api/vio/settings', json=outputs)
        assert saved.status_code == 200, saved.text
        assert saved.json() == dict(mavlink=mav, output_frame=frame, mount_rpy_deg=[0, -90, 0])
        args = device._startup.call_args.args
        assert args[:2] == ('configure-vio', mode)
        assert args[4:6] == (str(int(ros)), '49')
        assert json.loads(args[6] or 'null') == config
        device._board_script.assert_not_called()
        device._startup.reset_mock()
        response = client.post('/api/vio/start', json=outputs)
        assert response.status_code == 200, response.text
        assert [call.args for call in device._startup.call_args_list] == [args, ('start-vio',)]
        assert response.json()['vio_output'] == mode
        assert response.json()['mavlink'] == mav
        assert response.json()['output_frame'] == frame
        assert response.json()['mount_rpy_deg'] == [0, -90, 0]
        state.vio = {'state': 'stopped'}
        assert client.get('/api/vio/status').json() == response.json()
        assert state.ros.start.await_count == (2 if ros else 0)

        device._startup.reset_mock()
        response = client.post('/api/startup/settings', json={'program': 'vio', 'uvc_profile': '400p40'})
        assert response.status_code == 200, response.text
        device._startup.assert_called_once_with('configure', 'vio', '400p40')
        if not ros:
            device.ros_addresses.assert_not_called()


def test_invalid_vio_outputs_are_rejected(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        device = client.app.state.console.device
        device.vio_start = MagicMock()
        assert client.post('/api/vio/start', json={'ros': False, 'images': True}).status_code == 400
        for mav in ({}, {'mount_rpy_deg': [0, 181, 0]}, {'mount_rpy_deg': [0, 0, 0], 'baud': 1234},
                    {'mount_rpy_deg': [0, 0, 0], 'system_id': 0}):
            assert client.post('/api/vio/start', json={'mavlink': mav}).status_code == 422
        for data in ({'output_frame': 'frd'}, {'output_frame': 'ned'}, {'output_frame': 'flu', 'mount_rpy_deg': [0, 181, 0]},
                     {'output_frame': 'raw', 'mavlink': {'mount_rpy_deg': [0, 0, 0]}}):
            assert client.post('/api/vio/start', json=data).status_code == 422
        device.vio_start.assert_not_called()


@pytest.mark.parametrize('body', [None, {}])
def test_start_without_options_uses_saved_serial_only_settings(tmp_path, body):
    with TestClient(create_app(tmp_path)) as client:
        state = client.app.state.console
        device = state.device
        device.info = {'connected': True}
        device.close_session = MagicMock()
        device.vio_status = MagicMock(side_effect=[{'state': 'stopped'}, {'state': 'running', 'pid': 42}])
        device._startup = MagicMock(side_effect=['{"vio_output":"off","mavlink":{"baud":115200}}', ''])
        state.ros.start = AsyncMock()
        assert client.post('/api/vio/start', json=body).status_code == 200
        assert [call.args for call in device._startup.call_args_list] == [('settings',), ('start-vio',)]
        state.ros.start.assert_not_awaited()


def test_legacy_mount_and_old_binary(tmp_path):
    with TestClient(create_app(tmp_path)) as client:
        device = client.app.state.console.device
        device.info = {'connected': True}
        device.ros_addresses = lambda: ('127.0.0.1', '127.0.0.1')
        legacy = {'enabled': True, 'mount_rpy_deg': [0, -45, 0], 'baud': 230400, 'system_id': 2}
        device._startup = MagicMock(return_value=json.dumps({'mavlink': legacy}))
        settings = client.get('/api/startup/settings').json()
        assert settings == dict(output_frame='frd', mount_rpy_deg=[0, -45, 0], mavlink=dict(baud=230400, system_id=2))
        device._startup.reset_mock()
        device.execute = MagicMock(return_value='SCHUR_MAVLINK_CONFIG')
        response = client.post('/api/vio/settings', json=settings)
        assert response.status_code == 400 and 'SchurVINS' in response.text
        device._startup.assert_not_called()
        device.execute = MagicMock(return_value='output_frame')
        assert client.post('/api/vio/settings', json={'mavlink': legacy}).json() == settings
        assert json.loads(device._startup.call_args.args[6]) == dict(legacy, output_frame='frd')
        assert client.post('/api/vio/settings', json={'mavlink': dict(legacy, enabled=False)}).status_code == 200
        assert json.loads(device._startup.call_args.args[6])['enabled'] is False


@pytest.mark.parametrize('retired', ['raw', 'imu_level'])
def test_old_output_frame_preserves_mount_on_read_but_cannot_be_saved(tmp_path, retired):
    with TestClient(create_app(tmp_path)) as client:
        device = client.app.state.console.device
        device.info = {'connected': True}
        old = dict(enabled=False, output_frame=retired, mount_rpy_deg=[10, -30, 90])
        device._startup = MagicMock(return_value=json.dumps({'mavlink': old}))
        settings = client.get('/api/startup/settings').json()
        assert settings == dict(mount_rpy_deg=old['mount_rpy_deg'], mavlink=None)
        device._startup.reset_mock()
        for frame in (retired, None):
            response = client.post('/api/vio/settings', json=dict(settings, output_frame=frame))
            assert response.status_code == 422
        device._startup.assert_not_called()
