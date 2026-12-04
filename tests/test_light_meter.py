import json
from io import BytesIO
import struct
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import paramiko
import pytest
from fastapi.testclient import TestClient

from tide_configurator.app import create_app
from tide_configurator.light_meter import analyze
from tide_configurator.device import Device


def samples(path, noisy=True, dark=False):
    n = 2400
    t = np.arange(n)/989.94
    random = np.random.default_rng(123)
    with path.open('wb') as stream:
        for i, stamp in enumerate(t):
            phase = 2*np.pi*100.07*stamp
            levels = [0]*24
            if not dark:
                levels[1] = round((40+4*np.cos(phase)+.6*np.cos(2*phase))*100)
                if noisy:
                    levels[0] = round((65+12*np.cos(phase)+random.uniform(-20, 20))*100)
            stream.write(struct.pack('<Q48H', 10**9+round(stamp*10**9), *levels, *([0]*24)))
    return path


def test_fit_selects_stable_region_and_keeps_original_samples(tmp_path):
    path = samples(tmp_path/'samples.bin')
    result = analyze(path)
    assert result['roi'] == 1
    assert result['frequency_hz'] == pytest.approx(100.07, abs=.005)
    assert result['sampling_hz'] == pytest.approx(989.94, abs=.001)
    assert result['waveform_r2'] > .995
    assert result['sample_count'] == 2400 and len(result['samples']) == 2400
    assert result['missing_edges'] == 0
    assert result['model']['measurement_exposure_ms'] == .4914
    assert len(result['model']['cosine']) > 1
    json.dumps(result, allow_nan=False)


@pytest.mark.parametrize('damage', ['trailing', 'reversed', 'dark'])
def test_invalid_or_unusable_measurements_are_rejected(tmp_path, damage):
    path = samples(tmp_path/'samples.bin', dark=damage == 'dark')
    if damage == 'trailing':
        path.write_bytes(path.read_bytes()+b'x')
    if damage == 'reversed':
        raw = path.read_bytes()
        path.write_bytes(raw[104:208]+raw[:104]+raw[208:])
    with pytest.raises(ValueError):
        analyze(path)


def wait_finished(client):
    deadline = time.monotonic()+5
    while time.monotonic() < deadline:
        state = client.get('/api/startup/light-meter').json()
        if state['state'] != 'running':
            return state
        time.sleep(.02)
    raise AssertionError('Metering did not finish')


def test_async_api_progress_duplicate_guard_and_persistence(tmp_path, monkeypatch):
    workspace = tmp_path/'workspace'
    started, release = threading.Event(), threading.Event()
    path = samples(tmp_path/'samples.bin', noisy=False)
    with TestClient(create_app(workspace)) as client:
        state = client.app.state.console
        assert client.post('/api/startup/light-meter').status_code == 400
        state.device.info = dict(connected=True, host='192.168.123.99')
        state.device.vio_status = lambda: {'state': 'stopped'}

        def capture(identifier, progress):
            progress('capturing')
            started.set()
            assert release.wait(4)
            progress('downloading')
            return path, '400p50-lock'

        state.device.measure_light = capture
        assert client.post('/api/startup/light-meter').status_code == 202
        assert started.wait(2)
        assert client.get('/api/startup/light-meter').json()['stage'] == 'capturing'
        assert client.post('/api/startup/light-meter').status_code == 409
        release.set()
        result = wait_finished(client)
        assert result['state'] == 'complete'
        assert result['result']['restored_profile'] == '400p50-lock'
        assert (workspace/'light-meter/latest.json').is_file()
        identifier = result['result']['id']
    with TestClient(create_app(workspace)) as client:
        assert client.get('/api/startup/light-meter').json()['result']['id'] == identifier


def test_preview_and_vio_guard_and_capture_errors(tmp_path):
    with TestClient(create_app(tmp_path/'workspace')) as client:
        state = client.app.state.console
        state.device.info = dict(connected=True)
        state.recorder = {'state': 'preview'}
        assert client.post('/api/startup/light-meter').status_code == 400
        state.recorder = None
        state.device.vio_status = lambda: {'state': 'running'}
        state.device.measure_light = MagicMock()
        assert client.post('/api/startup/light-meter').status_code == 202
        assert 'VIO' in wait_finished(client)['error']
        state.device.measure_light.assert_not_called()
        state.device.vio_status = lambda: {'state': 'stopped'}
        state.device.measure_light.side_effect = RuntimeError('capture test failure')
        assert client.post('/api/startup/light-meter').status_code == 202
        assert wait_finished(client)['error'] == 'capture test failure'


def test_device_downloads_only_its_completed_measurement(tmp_path):
    identifier = 'a'*32
    device = Device(tmp_path)
    device.client = MagicMock()
    done = dict(id=identifier, state='complete', stage='complete', restored_profile='400p50-lock')
    device.execute = MagicMock(side_effect=['{}', json.dumps(done)])
    device._wait_for_uvc = lambda read, completed, timeout: read()
    payload = b'\0'*(3400*104)
    session = device.client.open_sftp.return_value
    session.__enter__.return_value = session
    session.open.side_effect = lambda path, mode: BytesIO(payload if path.endswith('/survey.bin') else b'meter log')
    progress = []
    path, restored = device.measure_light(identifier, progress.append)
    assert path.read_bytes() == payload
    assert path.parent.name == identifier
    assert restored == '400p50-lock'
    assert progress == ['complete', 'downloading']
    session.__exit__.assert_called_once_with(None, None, None)
    with pytest.raises(ValueError):
        device.measure_light('../other')


def test_device_rejects_stale_job_or_failed_restore_before_download(tmp_path):
    device = Device(tmp_path)
    device.client = MagicMock()
    device.execute = MagicMock(side_effect=['{}', json.dumps(dict(id='b'*32, state='complete'))])
    device._wait_for_uvc = lambda read, completed, timeout: read()
    with pytest.raises(RuntimeError, match='标识不匹配'):
        device.measure_light('a'*32)
    device.client.open_sftp.assert_not_called()
    device.execute = MagicMock(side_effect=['{}', 'restore failed'])
    device._wait_for_uvc = lambda read, completed, timeout: dict(state='failed')
    with pytest.raises(RuntimeError, match='restore failed'):
        device.measure_light('a'*32)
    device.client.open_sftp.assert_not_called()


@pytest.mark.parametrize('stall', ['handshake', 'download'])
def test_download_deadline_releases_the_device(tmp_path, monkeypatch, stall):
    identifier = 'a'*32
    device = Device(tmp_path)
    client = device.client = MagicMock()
    transport = client.get_transport.return_value
    closed = threading.Event()
    transport.close.side_effect = closed.set
    device.execute = lambda args: '{}'
    device._wait_for_uvc = lambda read, completed, timeout: dict(state='complete')
    deadline = device._ssh_deadline
    monkeypatch.setattr(device, '_ssh_deadline', lambda client: deadline(client, timeout=.05))

    def wait_for_lost_reply(*args, **kwargs):
        assert closed.wait(2), 'Download still holds the device lock'
        raise paramiko.SSHException('Channel closed')

    wait = client.open_sftp if stall == 'handshake' else client.open_sftp.return_value.__enter__.return_value.open
    wait.side_effect = wait_for_lost_reply
    with pytest.raises(TimeoutError, match='设备 SSH 响应超时'):
        device.measure_light(identifier)
    transport.close.assert_called_once_with()
    assert not (tmp_path/'light-meter'/identifier/'samples.bin').exists()
