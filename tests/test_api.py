import errno
import io
import json
import asyncio
import threading
import time
from unittest.mock import AsyncMock, MagicMock
from pathlib import Path
import sys

from fastapi.testclient import TestClient
import paramiko
import pytest
import yaml

from tide_calibration.recording import HEADER, MAGIC
from tide_configurator.app import create_app, State
from tide_configurator.boards import load_board
from tide_configurator.jobs import Jobs
from tide_configurator.device import Device


def capture(path):
    path.mkdir()
    (path / 'COMPLETE').touch()
    (path / 'metadata.yaml').write_text(yaml.safe_dump(dict(schema='tidesense-dataset-v2', complete=True, pairs=3, imu_samples=41)))
    with (path / 'frames.bin').open('wb') as stream:
        stream.write(MAGIC)
        for i in range(3):
            t = 10**9+i*50_000_000
            stream.write(HEADER.pack(0x54444341, 1, 640, 400, i+1, t, t+2_000_000, i, i, 1, 0))
            stream.write(bytes(2*640*400))
    (path / 'imu.csv').write_text(''.join(f'{950_000_000+i*5_000_000},0,0,0,0,0,9.8\n' for i in range(41)))


def test_local_origin_and_screen_target(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        assert client.get('/api/boards').json() == [
            {'id': 'tidesense', 'model': 'TideSense', 'default_host': '192.168.123.99', 'camera_count': 2},
            {'id': 'tidesense_nano', 'model': 'TideSense Nano', 'default_host': '192.168.123.98', 'camera_count': 1},
        ]
        response = client.get('/api/state')
        assert response.status_code == 200
        assert not response.json()['device']['connected']
        assert client.post('/api/device/disconnect', headers={'Origin': 'https://example.com'}).status_code == 403
        assert client.get('/api/state', headers={'Host': 'untrusted.example'}).status_code == 400
        spec = client.get('/api/target').json()
        assert spec['cols'] == 6 and spec['rows'] == 4
        assert client.get('/api/target.svg').headers['content-type'].startswith('image/svg+xml')
        assert 'guidance' not in response.json()
        with client.websocket_connect('/api/events') as socket:
            assert socket.receive_json()['captures'] == []


def test_host_key_change_requires_explicit_removal(tmp_path, monkeypatch):
    monkeypatch.setenv('HOME', str(tmp_path))
    path = tmp_path / '.ssh' / 'known_hosts'
    path.parent.mkdir()
    host = '192.168.123.99'
    old, new = paramiko.ECDSAKey.generate(), paramiko.ECDSAKey.generate()
    original = f'{host} {old.get_name()} {old.get_base64()}\n'
    path.write_text(original)
    endpoint = '/api/device/forget-host-key'
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        device = client.app.state.console.device
        device.connect = MagicMock(side_effect=paramiko.BadHostKeyException(host, new, old))
        response = client.post('/api/device/connect', json={'host': host})
        assert response.status_code == 409
        assert new.fingerprint in response.json()['detail']
        assert client.post(endpoint, json={'host': '*'}).status_code == 422
        assert client.post(endpoint, json={'host': host}, headers={'Origin': 'https://example.com'}).status_code == 403
        device.info = {'connected': True}
        assert client.post(endpoint, json={'host': host}).status_code == 400
        assert path.read_text() == original
        device.info = {'connected': False}
        assert client.post(endpoint, json={'host': host}).json() == {'removed': True}
        assert path.read_text() == ''
        assert client.post(endpoint, json={'host': host}).json() == {'removed': False}
        device.connect.assert_called_once()


def test_startup_settings_read_and_save_on_device(tmp_path, monkeypatch):
    monkeypatch.setenv('ROS_DOMAIN_ID', '24')
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        assert client.get('/api/startup/settings').status_code == 400
        device = client.app.state.console.device
        device.info = {'connected': True}
        device.ros_addresses = lambda: ('192.168.123.23', '192.168.123.99')
        current = dict(program='uvc', uvc_profile='400p40', vio_output='pose', uvc_state='active')
        device._startup = MagicMock(side_effect=[
            json.dumps(current),
            json.dumps(dict(current, program='vio')),
            '',
        ])
        assert client.get('/api/startup/settings').json() == current
        bad = client.post('/api/startup/settings', json=dict(program='bad', uvc_profile='400p40', vio_output='pose'))
        assert bad.status_code == 422
        response = client.post('/api/startup/settings',
                               json=dict(program='vio', uvc_profile='400p40'))
        assert response.status_code == 200
        assert response.json()['vio_output'] == 'pose'
        device._startup.assert_called_with('configure', 'vio', '400p40')
        assert client.post('/api/startup/uvc/stop').json() == {'ok': True}
        device._startup.assert_called_with('stop-uvc')


def test_reboot_requires_connected_idle_device_and_refreshes_state(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        service = client.app.state.console
        device = service.device
        endpoint = '/api/device/reboot'
        assert client.post(endpoint).status_code == 400
        device.info = {'connected': True}
        service.vio_transfer['status'] = 'running'
        device.reboot = MagicMock()
        device.vio_status = MagicMock(return_value={'state': 'stopped'})
        assert client.post(endpoint).status_code == 400
        device.reboot.assert_not_called()

        def reboot():
            assert service.snapshot()['device_reconnecting'] is True

        service.vio_transfer['status'] = 'idle'
        device.reboot.side_effect = reboot
        service.recorder = {'state': 'preview'}
        assert client.post(endpoint).json() == {'ok': True}
        device.reboot.assert_called_once()
        device.vio_status.assert_called_once()
        snapshot = client.get('/api/state').json()
        assert snapshot['device_reconnecting'] is False
        assert snapshot['recorder'] is None
        assert snapshot['vio']['state'] == 'stopped'


def test_uvc_phase_profile_can_be_saved_and_started_separately(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        path = '/api/startup/uvc/phase-lock'
        assert client.post(path).status_code == 400
        device = client.app.state.console.device
        device.info = {'connected': True}
        current = dict(program='uvc', uvc_profile='400p50-lock', vio_output='pose', uvc_state='active')
        device.startup_settings_save = MagicMock(return_value=current)
        device.uvc_phase_status = MagicMock(return_value=dict(live_profile='400p40', phase_status='idle'))
        device.uvc_phase_start = MagicMock(return_value=dict(live_profile='400p50-lock', phase_status='locked'))
        device.vio_status = MagicMock(return_value={'state': 'running'})
        options = dict(program='uvc', uvc_profile='400p50-lock', vio_output='pose')
        assert client.post('/api/startup/settings', json=options).json() == current
        device.startup_settings_save.assert_called_once_with('uvc', '400p50-lock')
        assert client.get(path).json() == {'live_profile': '400p40', 'phase_status': 'idle'}
        assert client.post(path).status_code == 400
        device.uvc_phase_start.assert_not_called()
        device.vio_status.return_value = {'state': 'stopped'}
        assert client.post(path).json() == {'live_profile': '400p50-lock', 'phase_status': 'locked'}
        device.uvc_phase_start.assert_called_once_with()


@pytest.mark.parametrize('profile,phase', [('events50', 'locked'), ('events210', 'idle')])
def test_event_profile_save_and_start_are_independent(tmp_path, profile, phase):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        service = client.app.state.console
        device = service.device
        path = f'/api/startup/uvc/apply/{profile}'
        assert client.post(path).status_code == 400
        device.info = {'connected': True}
        settings = dict(program='uvc', uvc_profile=profile)
        device.startup_settings_save = MagicMock(return_value=settings)
        device.vio_status = MagicMock(return_value={'state': 'running'})
        device.execute = MagicMock()
        assert client.post('/api/startup/settings', json=settings).json() == settings
        assert client.post(path).status_code == 400
        device.vio_status.return_value = {'state': 'stopped'}
        service.recorder = {'state': 'preview'}
        assert client.post(path).status_code == 400
        service.recorder = None
        device.execute.assert_not_called()
        status = dict(live_profile=profile, phase_status=phase)
        device._wait_for_uvc = MagicMock(return_value=status)
        assert client.post(path).json() == status
        device.execute.assert_called_once_with([device._uvc_script, 'apply-profile', profile])
        device.startup_settings_save.assert_called_once_with('uvc', profile)
        assert client.post('/api/startup/uvc/apply/400p40').status_code in (404, 405)


@pytest.mark.parametrize('live,phase', [('events210', 'failed'), ('events210', 'locked'),
                                        ('events210', 'fallback'), ('400p210', 'idle'),
                                        ('events50', 'idle'), ('', 'idle')])
def test_events210_waits_for_switch_and_rejects_wrong_result(tmp_path, live, phase):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        device = client.app.state.console.device
        device.info = {'connected': True}
        device.vio_status = MagicMock(return_value={'state': 'stopped'})
        device.execute = MagicMock()

        def wait(read, completed, timeout):
            assert not completed(dict(live_profile='events210', phase_status='measuring'))
            result = dict(live_profile=live, phase_status=phase)
            assert completed(result)
            return result

        device._wait_for_uvc = wait
        response = client.post('/api/startup/uvc/apply/events210')
        assert response.status_code == 400
        assert 'events210' in response.json()['detail']


@pytest.mark.parametrize('phase', ['fallback', 'failed'])
def test_events50_distinguishes_live_video_from_wrong_profile(tmp_path, phase):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        device = client.app.state.console.device
        device.info = {'connected': True}
        device.vio_status = MagicMock(return_value={'state': 'stopped'})
        device.execute = MagicMock()
        status = dict(live_profile='events50', phase_status=phase)
        device._wait_for_uvc = MagicMock(return_value=status)
        path = '/api/startup/uvc/apply/events50'
        assert client.post(path).json() == status
        device._wait_for_uvc.return_value = dict(live_profile='400p50-ae', phase_status=phase)
        assert client.post(path).status_code == 400


def test_auto_exposure_profile_save_start_and_busy_guards(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        device = client.app.state.console.device
        path = '/api/startup/uvc/auto-exposure'
        assert client.post(path).status_code == 400
        device.info = {'connected': True}
        current = dict(program='uvc', uvc_profile='400p50-ae', vio_output='pose', uvc_state='active')
        device.startup_settings_save = MagicMock(return_value=current)
        device.uvc_auto_start = MagicMock(return_value=dict(live_profile='400p50-ae', phase_status='idle'))
        device.vio_status = MagicMock(return_value={'state': 'running'})
        assert client.post('/api/startup/settings', json=dict(program='uvc', uvc_profile='400p50-ae', vio_output='pose')).json() == current
        assert client.post(path).status_code == 400
        device.uvc_auto_start.assert_not_called()
        device.vio_status.return_value = {'state': 'stopped'}
        client.app.state.console.recorder = {'state': 'preview'}
        assert client.post(path).status_code == 400
        client.app.state.console.recorder = None
        assert client.post(path).json()['live_profile'] == '400p50-ae'
        device.uvc_auto_start.assert_called_once_with()


def test_import_is_readonly_persists_and_rejects_incomplete(tmp_path):
    source = tmp_path / 'capture'
    capture(source)
    original = {p.name: p.read_bytes() for p in source.iterdir()}
    workspace = tmp_path / 'workspace'
    with TestClient(create_app(workspace)) as client:
        response = client.post('/api/captures/import', json={'path': str(source)})
        assert response.status_code == 200, response.text
        item = response.json()
        deadline = time.monotonic()+5
        while time.monotonic()<deadline:
            item = next(c for c in client.get('/api/state').json()['captures'] if c['id']==item['id'])
            if item['status'] != 'preparing':break
            time.sleep(.02)
        assert item.get('prepared')
        assert item['pairs'] == 3 and item['status'] == 'complete'
        response = client.post('/api/calibrations', json={'capture_id': item['id'], 'lens': 'wide', 'noise': 'update_rate: null', 'board_width_mm': 259.2})
        assert response.status_code == 400
        assert not list((workspace / 'jobs').iterdir())
    assert original == {p.name: p.read_bytes() for p in source.iterdir()}
    with TestClient(create_app(workspace)) as client:
        assert client.get('/api/state').json()['captures'][0]['id'] == item['id']
        (source / 'INCOMPLETE').touch()
        response = client.post('/api/captures/import', json={'path': str(source)})
        assert response.status_code == 400


def test_nano_camera_settings_use_shared_api_without_stereo_controls(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        device = client.app.state.console.device
        device.board = load_board('tidesense_nano')
        device.info = {'connected': True, 'board': device.board.id}
        device.execute = MagicMock(return_value='/dev/mmcblk0p1 /mnt/sdcard vfat rw 0 0')
        device._read_camera_settings = MagicMock(return_value=({}, []))
        endpoint = '/api/camera/settings'
        assert client.get(endpoint).json()['exposure_max_us'] == 500
        assert client.post(endpoint, json={'exposure_max_us': 5}).status_code == 400
        assert client.post(endpoint, json={'exposure_max_us': 500, 'right_inverted': True}).status_code == 400
        options = {'exposure_max_us': 600, 'left_inverted': True}
        device.camera_settings_save = MagicMock(return_value=options)
        assert client.post(endpoint, json=options).json() == options
        device.camera_settings_save.assert_called_once_with(600, True, None)
        assert client.get('/api/startup/settings').status_code == 400


def test_nano_preview_uses_single_camera_status_and_pose_only_vio(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        device = client.app.state.console.device
        device.board = load_board('tidesense_nano')
        device.info = {'connected': True, 'board': device.board.id}
        device.execute = MagicMock(side_effect=lambda args: (
            '' if args == ['cat', '/proc/mounts'] else 'sensor_bound\naccelerometer\ngyroscope'
        ))
        assert client.get('/api/device/nano-status').json() == {
            'preview_service': False, 'sensor_bound': True, 'accelerometer': True, 'gyroscope': True,
        }
        device.preview = MagicMock(return_value={'state': 'preview'})
        device.capture_profile = MagicMock(return_value={
            'default_mode': [640, 400], 'modes': [[640, 400], [1280, 800]],
            'camera_hz': 20.8, 'imu_hz': 208, 'camera_count': 1,
        })
        device.close_session = MagicMock()
        device.request = MagicMock(return_value={'state': 'preview', 'sequence': 1, 'width': 640, 'height': 400})

        device.vio_status = MagicMock(return_value={'state': 'stopped'})
        assert client.get('/api/vio/status').json() == {'state': 'stopped'}
        assert client.post('/api/vio/start', json={'images': True}).status_code == 400
        device.close_session.assert_not_called()
        assert client.post('/api/recordings', json={'kind': 'dataset'}).status_code == 400
        assert client.get('/api/camera/capture-profile').json()['imu_hz'] == 208
        assert client.post('/api/preview', json={'width': 640, 'height': 480}).status_code == 400
        assert client.post('/api/preview', json={'width': 640, 'height': 400}).status_code == 200
        device.preview.assert_called_once_with(640, 400)
        with client.websocket_connect('/api/events') as socket:
            frame = socket.receive_json()['frame']
            if frame is None:
                frame = socket.receive_json()['frame']
            assert frame == {'sequence': 1, 'width': 640, 'height': 400, 'camera_mask': 1}
        assert client.delete('/api/preview').status_code == 200
        device.close_session.assert_called_once_with()
        assert client.get('/api/state').json()['frame'] is None


@pytest.mark.parametrize('already_previewing', [True, False])
def test_nano_recording_keeps_preview_session(tmp_path, already_previewing):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        service = client.app.state.console
        d = service.device
        d.board = load_board('tidesense_nano')
        d.info = dict(connected=True, board=d.board.id, host='nano')
        d.client = MagicMock()
        d.vio_status = MagicMock(return_value={'state': 'stopped'})
        d.execute = MagicMock(return_value='/dev/mmcblk0p1 /mnt/sdcard vfat rw 0 0')
        sftp = d.client.open_sftp.return_value
        sftp.lstat.side_effect = FileNotFoundError(errno.ENOENT, 'missing')
        sftp.open.return_value.__enter__.return_value.read.return_value = b'TideConfigurator\n'
        d._close_session = MagicMock()
        status = dict(state='preview', sequence=1, width=640, height=400, pairs=0, elapsed=0)

        def launch(width, height):
            d.remote = '/tmp/session'
            d.http_token = 'test-preview'
            return d._preview_info(dict(status, preview_port=8000))

        def request(msg):
            if msg['command'] == 'start':
                assert msg['output'].startswith('/mnt/sdcard/tide-configurator/dataset-')
                assert len(msg['recording_id']) == 32
                status.update(state='recording', recording_id=msg['recording_id'])
            if msg['command'] == 'stop':
                status.update(state='preview', pairs=22, elapsed=1., complete=True)
            return dict(status, preview_port=8000)

        d._launch = MagicMock(side_effect=launch)
        d.request = MagicMock(side_effect=request)
        if already_previewing:
            assert client.post('/api/preview', json={}).status_code == 200
        result = client.post('/api/recordings', json={'kind': 'dataset', 'seconds': 0})
        assert result.status_code == 200
        url = '/api/preview/stream.mjpg?session=test-preview'
        assert client.get('/api/state').json()['preview_url'] == url
        assert client.post('/api/recordings/stop').status_code == 200
        with client.websocket_connect('/api/events') as socket:
            for _ in range(15):
                snapshot = socket.receive_json()
                if snapshot['captures'][0]['status'] == 'complete':
                    break
        assert snapshot['captures'][0]['status'] == 'complete'
        assert snapshot['preview_url'] == url
        assert snapshot['frame']['camera_mask'] == 1
        d._launch.assert_called_once_with(None, None)
        d._close_session.assert_not_called()
        d.client = None


def test_nano_preview_is_relayed_without_reencoding(tmp_path, monkeypatch):
    body = b'--frame\r\nContent-Type: image/jpeg\r\n\r\n\xff\xd8\xff\xd9\r\n'
    upstream = io.BytesIO(body)
    upstream.headers = {'Content-Type': 'multipart/x-mixed-replace; boundary=frame'}
    opener = MagicMock()
    opener.open.return_value = upstream
    monkeypatch.setattr('tide_configurator.device.build_opener', lambda *_: opener)
    with TestClient(create_app(tmp_path)) as client:
        device = client.app.state.console.device
        device.board = load_board('tidesense_nano')
        device.info = {'connected': True, 'host': '192.168.123.98'}
        device.http_token = 'a' * 32
        device._preview_info({'state': 'preview', 'preview_port': 8123})
        assert client.get('/api/preview/stream.mjpg?session=old').status_code == 404
        opener.open.assert_not_called()
        response = client.get(device.preview_url)
        assert response.content == body
        assert response.headers['content-type'] == upstream.headers['Content-Type']
        assert upstream.closed
        opener.open.assert_called_once_with('http://192.168.123.98:8123/' + 'a' * 32 + '/stream.mjpg', timeout=5)


def test_recording_path_and_status_are_forwarded_to_device(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        state = client.app.state.console
        state.device.info = {'connected': True, 'host': 'device'}
        calls = []
        def start(kind, output, seconds):
            calls.append((kind, output, seconds))
            return output, {'state': 'preparing', 'recording_id': 'a'*32}
        state.device.start = start
        response = client.post('/api/recordings', json={'kind': 'dataset', 'output': '/mnt/data/custom name', 'seconds': 0})
        assert response.status_code == 200
        assert calls == [('dataset', '/mnt/data/custom name', 0)]
        assert response.json()['status'] == 'preparing'
        assert client.post('/api/recordings', json={'kind': 'dataset'}).status_code == 400
        state.active = None


def test_artifact_allowlist_and_job_identifier(tmp_path):
    with TestClient(create_app(tmp_path / 'workspace')) as client:
        assert client.get('/api/calibrations/not-an-id/log').status_code == 400
        assert client.get('/api/calibrations/' + 'a'*32 + '/files/imu.yaml').status_code == 404


def test_running_job_becomes_interrupted_after_server_restart(tmp_path):
    folder = tmp_path / 'jobs' / ('a'*32)
    folder.mkdir(parents=True)
    (folder / 'job.json').write_text(json.dumps(dict(id='a'*32, status='running', created='2026-01-01')))
    jobs = Jobs(tmp_path)
    assert jobs.all()[0]['status'] == 'interrupted'


def test_stale_status_cannot_complete_or_fail_a_new_recording(tmp_path):
    async def run():
        state = State(tmp_path)
        state.active = 'a'*32
        state.captures.append(dict(id=state.active, status='preparing', pairs=0, elapsed=0))
        calls = 0
        def request(command):
            nonlocal calls
            calls += 1
            if calls == 1:
                return dict(state='preview', recording_id='old', pairs=81, elapsed=4, complete=True, error='')
            return dict(state='recording', recording_id='a'*32, pairs=5, elapsed=.2, complete=False, error='')
        state.device.request = request
        task = asyncio.create_task(state.poll())
        await asyncio.sleep(.65)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert state.active == 'a'*32
        assert state.captures[0]['status'] == 'recording'
        assert state.captures[0]['pairs'] == 5
    asyncio.run(run())


@pytest.mark.parametrize('camera_mask', [1, 2, 3])
def test_preview_publishes_available_cameras_without_failing(tmp_path, camera_mask):
    async def run():
        state = State(tmp_path)
        state.device.preview_url = 'http://device/stream.mjpg'
        state.device.request = MagicMock(return_value=dict(
            state='preview', sequence=1, width=640, height=400,
            left_ns=1_000_000_000 if camera_mask & 1 else 0,
            right_ns=1_002_000_000 if camera_mask & 2 else 0,
            camera_mask=camera_mask,
        ))
        task = asyncio.create_task(state.poll())
        try:
            async def wait_for_frame():
                while state.frame is None:
                    await asyncio.sleep(.01)
            await asyncio.wait_for(wait_for_frame(), 2)
            snapshot = state.snapshot()
            assert snapshot['frame']['camera_mask'] == camera_mask
            assert snapshot['recorder']['state'] == 'preview'
            assert snapshot['preview_url'] == 'http://device/stream.mjpg'
            assert snapshot['error'] == ''
        finally:
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
    asyncio.run(run())


def test_unplug_clears_device_preview_and_interrupts_recording(tmp_path):
    async def run():
        state = State(tmp_path)
        client = state.device.client = MagicMock()
        state.device.info = {'connected': True, 'host': 'device'}
        state.device.remote = '/tmp/preview'
        state.device.preview_url = state.device.http_base = 'http://device/stream.mjpg'
        state.device.http_token = 'token'
        state.device.cpu_counters = MagicMock(side_effect=EOFError('SSH closed'))
        state.ros.stop = AsyncMock()
        state.recorder = {'state': 'recording'}
        state.frame = {'sequence': 8}
        state.active = 'a'*32
        state.captures.append(dict(id=state.active, status='recording', pairs=8))
        state.poller = asyncio.create_task(asyncio.sleep(60))
        state.cpu_poller = asyncio.create_task(state.poll_cpu())
        await asyncio.wait_for(state.cpu_poller, 2)
        snapshot = state.snapshot()
        assert not snapshot['device']['connected']
        assert state.device.client is None and state.device.remote is None
        assert state.device.http_base is None and state.device.http_token is None
        assert snapshot['recorder'] is None and snapshot['frame'] is None
        assert snapshot['preview_url'] is None and snapshot['cpu_percent'] is None
        assert snapshot['vio']['state'] == 'disconnected'
        assert state.active is None and state.poller is None
        assert state.captures[0]['status'] == 'interrupted'
        assert '连接已中断' in snapshot['error']
        assert json.loads((tmp_path / 'captures.json').read_text())[0]['status'] == 'interrupted'
        client.exec_command.assert_not_called()
        client.open_sftp.assert_not_called()
        state.ros.stop.assert_awaited_once()
    asyncio.run(run())


def test_silent_network_loss_times_out_and_releases_ssh(tmp_path, monkeypatch):
    monkeypatch.setattr('tide_configurator.app.CONNECTION_TIMEOUT', .05)
    released = threading.Event()
    async def run():
        state = State(tmp_path)
        client = state.device.client = MagicMock()
        state.device.info = {'connected': True}
        client.get_transport.return_value.close.side_effect = released.set
        def stalled_probe():
            assert released.wait(2)
            raise EOFError('closed')
        state.device.cpu_counters = stalled_probe
        try:
            await asyncio.wait_for(state.poll_cpu(), 1)
            assert released.is_set()
            assert not state.device.info['connected']
            assert state.device.client is None
        finally:
            released.set()
    asyncio.run(run())


def test_old_connection_failure_cannot_clear_a_new_connection(tmp_path):
    async def run():
        state = State(tmp_path)
        old = MagicMock()
        new = state.device.client = MagicMock()
        state.device.info = {'connected': True, 'host': 'new-device'}
        await state.connection_lost(old)
        assert state.device.client is new
        assert state.device.info == {'connected': True, 'host': 'new-device'}
        old.close.assert_not_called()
    asyncio.run(run())


def test_unplug_cancels_download_but_preserves_local_preparation(tmp_path):
    async def run():
        state = State(tmp_path)
        client = state.device.client = MagicMock()
        state.device.info = {'connected': True}
        identifier = 'c'*32
        state.transfers = {
            identifier: dict(status='running', stage='download'),
            'local': dict(status='running', stage='prepare'),
        }
        download = asyncio.create_task(asyncio.sleep(60), name=identifier)
        preparation = asyncio.create_task(asyncio.sleep(60), name='prepare')
        state.transfer_tasks.update([download, preparation])
        try:
            await state.connection_lost(client)
            assert download.cancelled() and download not in state.transfer_tasks
            assert state.transfers[identifier]['status'] == 'failed'
            assert not preparation.done()
            assert state.transfers['local']['status'] == 'running'
        finally:
            preparation.cancel()
            await asyncio.gather(preparation, return_exceptions=True)
    asyncio.run(run())


def test_preview_failure_keeps_recording_controls_and_state(tmp_path):
    async def run():
        state = State(tmp_path)
        state.active = 'b'*32
        state.captures.append(dict(id=state.active, status='recording', pairs=1, elapsed=0))
        def request(command):
            assert command == {'command': 'status'}
            return dict(state='recording', recording_id='b'*32, pairs=8, elapsed=.35, complete=False, error='', preview_error='hardware preview stalled')
        state.device.request = request
        task = asyncio.create_task(state.poll())
        await asyncio.sleep(.1)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert state.recorder['state'] == 'recording'
        assert state.active == 'b'*32
        assert state.captures[0]['pairs'] == 8
        assert state.snapshot()['error'] == 'hardware preview stalled'
        assert state.device.preview_url is None
    asyncio.run(run())


def test_start_during_status_request_does_not_accept_old_recording_state(tmp_path):
    async def run():
        state = State(tmp_path)
        entered, release = threading.Event(), threading.Event()
        calls = 0
        def request(command):
            nonlocal calls
            calls += 1
            if calls == 1:
                entered.set()
                release.wait(2)
                return dict(state='preview', recording_id='old', sequence=1, pairs=81, elapsed=4, complete=True, error='')
            return dict(state='recording', recording_id='c'*32, pairs=3, elapsed=.1, complete=False, error='')
        state.device.request = request
        task = asyncio.create_task(state.poll())
        assert await asyncio.to_thread(entered.wait, 2)
        state.active = 'c'*32
        state.captures.append(dict(id=state.active, status='preparing', pairs=0, elapsed=0))
        release.set()
        await asyncio.sleep(.65)
        task.cancel()
        try:
            await task
        except asyncio.CancelledError:
            pass
        assert state.active == 'c'*32
        assert state.captures[0]['status'] == 'recording'
        assert state.frame is None
    asyncio.run(run())


def test_retrieval_refuses_a_replaced_calibration_directory(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.remote = '/tmp/session'
    def request(command):
        if command['command'] == 'download':
            raise RuntimeError('设备上的临时录制已被替换')
        return {'ok': True, 'state': 'preview'}
    device.request = request
    destination = tmp_path / 'download'
    with pytest.raises(RuntimeError, match='已被替换'):
        device.retrieve('/mnt/data/tide-configurator/calibration', destination, lambda a, b: None, 'a'*32)
    assert not destination.exists()
    device.client.open_sftp.assert_not_called()


def test_recorder_exit_marks_capture_failed_with_native_reason(tmp_path):
    async def run():
        state = State(tmp_path)
        state.active = 'e'*32
        state.captures.append(dict(id=state.active, status='recording', pairs=176, elapsed=8.8))
        state.device.request = MagicMock(side_effect=RuntimeError('录制器连接已关闭'))
        state.device.preview_url = 'http://device/old-preview'
        reason = '录制失败：图像压缩或写盘速度跟不上采集，写入队列已满；数据不完整，请重新录制。'
        state.device.failure = lambda fallback: (reason, True)
        await state.poll()
        assert state.error == reason
        assert state.snapshot()['preview_url'] is None
        assert state.active is None
        assert state.captures[0]['status'] == 'failed'
        assert state.captures[0]['error'] == reason
    asyncio.run(run())


def test_failed_download_validation_reverts_completion_marker(tmp_path):
    async def run():
        state = State(tmp_path)
        item = dict(id='f'*32, status='complete', remote='/source', local=None)
        def retrieve(remote, local, progress, identifier):
            capture(local)
            (local / 'frames.bin').write_bytes(b'corrupt archive')
        state.device.retrieve = retrieve
        progress = dict(status='running')
        await state._retrieve(item, progress)
        assert progress['status'] == 'failed'
        destination = next((tmp_path / 'captures').iterdir())
        assert (destination / 'INCOMPLETE').is_file()
        assert not (destination / 'COMPLETE').exists()
        assert item['local'] is None
    asyncio.run(run())


def test_finalization_failure_survives_healthy_status(tmp_path):
    async def run():
        state = State(tmp_path)
        identifier = 'd'*32
        reason = 'Stored frame #730 bytes differ from verified encoded packet'
        state.active = identifier
        state.captures.append(dict(id=identifier, status='finalizing', pairs=20, elapsed=1))
        sequence = 0
        def request(command):
            nonlocal sequence
            sequence += 1
            return dict(state='preview', recording_id=identifier, pairs=20, elapsed=1,
                        complete=False, error=reason if sequence == 1 else '', sequence=sequence,
                        width=640, height=400, left_ns=sequence, right_ns=sequence)
        state.device.request = request
        task = asyncio.create_task(state.poll())
        try:
            await asyncio.sleep(.85)
            assert sequence >= 2
            assert state.error == ''
            assert state.snapshot()['error'] == reason
            assert state.captures[0]['status'] == 'failed'
            assert state.active is None
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    asyncio.run(run())
