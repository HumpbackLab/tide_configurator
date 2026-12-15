import json
import threading
import time
from unittest.mock import MagicMock

import numpy as np
import pytest
import yaml
from fastapi.testclient import TestClient

from tide_calibration.allan import SCAN, analyze, analyze_sensor, deviation, effective_walk, fit
from tide_calibration.pipeline import noise_config
from tide_configurator.app import create_app
from tide_configurator.boards import load_board


def synthetic(folder, seconds=1800):
    rng = np.random.default_rng(29)
    rate = 208
    n = seconds * rate
    scales = {}
    for name, bias, scale, density in [('gyro', [0.001, 0, 0], 1e-6, 3e-5),
                                       ('accel', [0, 0, 9.8], 4e-4, 5e-4)]:
        scales[name] = scale
        data = np.zeros(n, dtype=SCAN)
        data['ns'] = 10**9 + np.arange(n)*round(1e9/rate)
        noise = rng.normal(0, density*np.sqrt(rate), (n, 3))
        walk = np.cumsum(rng.normal(0, density*.35/np.sqrt(rate), (n, 3)), axis=0)
        data['xyz'] = np.rint((noise + walk + bias) / scale)
        data.tofile(folder / (name + '.bin'))
    return scales


def test_overlap_pools_pairs_without_bridging_gaps():
    raw = np.array([1, 3, 2, 8, 1, 500, 506, 501, 499], dtype=np.int16)
    segments = [(0, 5), (5, 9)]
    expected = []
    for m in [1, 2]:
        pairs = [raw[i:i+m].mean() - raw[i+m:i+2*m].mean()
                 for a, b in segments for i in range(a, b-2*m+1)]
        expected.append(np.sqrt(np.mean(np.square(pairs))/2))
    np.testing.assert_allclose(deviation(raw, segments, [1, 2]), expected)


def test_allan_fit_normalization_and_rejects_plateau():
    tau = np.geomspace(.005, 500, 80)
    assert fit(tau, .002 / np.sqrt(tau), False)['value'] == pytest.approx(.002)
    assert fit(tau, .0003 * np.sqrt(tau/3), True)['value'] == pytest.approx(.0003)
    for walk in (True, False):
        assert fit(tau, np.ones_like(tau), walk) is None
        assert fit(tau, np.zeros_like(tau), walk) is None


def test_synthetic_noise_produces_valid_nano_kalibr_file(tmp_path):
    report = analyze(tmp_path, synthetic(tmp_path))
    assert report['complete'] and not report['provisional']
    json.dumps(report, allow_nan=False)
    config = noise_config(tmp_path / 'imu.yaml', camera_count=1)
    assert config == report['parameters']
    assert config['update_rate'] == pytest.approx(208)
    for prefix, density in [('gyroscope', 3e-5), ('accelerometer', 5e-4)]:
        assert config[prefix+'_noise_density'] == pytest.approx(density, rel=.08)
        assert config[prefix+'_random_walk'] == pytest.approx(.35*density, rel=.3)
    assert (tmp_path/'allan.csv').read_text().startswith('sensor,tau_s,x,y,z')


def test_effective_walk_removes_white_variance_and_rejects_insufficient_support():
    tau = np.geomspace(1, 150, 60)
    dev = np.sqrt(.002**2 / tau + .00003**2 * tau / 3)
    dev[-1] *= 3  # a single tail outlier should not dominate
    assert effective_walk(tau, dev, .002)['value'] == pytest.approx(.00003)
    assert effective_walk(tau, dev, .02) is None
    assert effective_walk(tau[-4:], dev[-4:], .002) is None


def test_provisional_export_only_for_unresolved_walk_on_long_stationary_data(tmp_path, monkeypatch):
    # Fixed ADEV shapes make the fit outcome independent of random realizations.
    def curves(values, segments, factors):
        tau = factors * (round(1e9 / 208) * 1e-9)
        noise = .02 / np.sqrt(tau)
        return np.hypot(noise, next(components)(tau))

    monkeypatch.setattr('tide_calibration.allan.deviation', curves)
    scales = dict(gyro=1e-4, accel=1e-3)
    for seconds in (300, 3900):
        data = np.zeros(seconds * 208, dtype=SCAN)
        data['ns'] = 10**9 + np.arange(len(data))*round(1e9/208)
        data.tofile(tmp_path / 'gyro.bin')
        data['xyz'][:, 2] = 9807
        data.tofile(tmp_path / 'accel.bin')
        components = iter([lambda t: .005*np.sqrt(t/3), lambda t: .003, lambda t: .003]*2)
        result = analyze(tmp_path, scales)
        if seconds == 300:
            assert not result['complete'] and not result['provisional']
            assert not (tmp_path/'imu.yaml').exists()
    assert result['complete'] and result['provisional']
    for sensor in result['sensors'].values():
        assert sensor['estimated_walk_axes'] == ['Y', 'Z']
        assert 'method' not in sensor['axes'][0]['walk']
        assert sensor['axes'][1]['walk']['method'] == 'effective_tail'
    assert 'Provisional' in (tmp_path/'imu.yaml').read_text()
    assert noise_config(tmp_path/'imu.yaml', camera_count=1) == result['parameters']


def test_motion_gaps_and_short_data_do_not_create_noise_parameters(tmp_path):
    scales = synthetic(tmp_path, seconds=30)
    path = tmp_path / 'gyro.bin'
    data = np.fromfile(path, dtype=SCAN)
    data['ns'][1500:] += 500_000_000
    data['xyz'][3000:, 0] += 26000
    data.tofile(path)
    report = analyze(tmp_path, scales)
    assert not report['complete'] and not (tmp_path / 'imu.yaml').exists()
    stream = report['sensors']['gyro']
    assert stream['gaps'] == 1 and not stream['valid']
    data['ns'][30] = 1
    data.tofile(path)
    with pytest.raises(ValueError, match='时间戳'):
        analyze_sensor(path, scales['gyro'], 'gyro')
    data[:10].tofile(path)
    with pytest.raises(ValueError, match='样本不足'):
        analyze_sensor(path, scales['gyro'], 'gyro')


def connect(service):
    device = service.device
    device.board = load_board('tidesense_nano')
    device.info = dict(connected=True, board='tidesense_nano', host='nano')
    device.client = MagicMock()
    device.vio_status = MagicMock(return_value={'state': 'stopped'})
    device.close_session = MagicMock()


def wait_for_state(client, status):
    for _ in range(250):
        state = client.get('/api/state').json()['allan']
        if state['status'] == status:
            return state
        time.sleep(.02)
    pytest.fail(str(state))


def test_nano_only_exclusivity_stop_and_persisted_download(tmp_path, monkeypatch):
    started = threading.Event()

    def record(transport, folder, seconds, stop, progress):
        assert seconds == 60
        progress(elapsed=15, gyro=3120, accel=3120)
        started.set()
        assert stop.wait(5)
        return synthetic(folder)

    monkeypatch.setattr('tide_configurator.allan.capture', record)
    start = '/api/allan/start'
    with TestClient(create_app(tmp_path)) as client:
        service = client.app.state.console
        service.device.info = {'connected': True}
        assert client.post(start, json={'minutes': 1}).status_code == 400
        connect(service)
        for minutes in (0, 1441, True, 1.5):
            assert client.post(start, json={'minutes': minutes}).status_code == 422
        service.active = 'recording'
        assert client.post(start, json={'minutes': 1}).status_code == 400
        service.active = None
        service.device.vio_status.return_value = {'state': 'running'}
        assert client.post(start, json={'minutes': 1}).status_code == 400
        service.device.vio_status.return_value = {'state': 'stopped'}
        service.recorder = {'state': 'preview'}
        assert client.post(start, json={'minutes': 1}).status_code == 200
        service.device.close_session.assert_called_once()
        assert service.recorder is None and started.wait(2)
        for path, body in [(start, {'minutes': 1}), ('/api/preview', {}), ('/api/vio/start', {}),
                           ('/api/recordings', {'kind': 'dataset'}), ('/api/device/reboot', {}),
                           ('/api/device/disconnect', {})]:
            assert client.post(path, json=body).status_code == 400
        assert client.post('/api/allan/stop').status_code == 200
        run = wait_for_state(client, 'complete')
        assert run['complete']
    with TestClient(create_app(tmp_path)) as client:
        assert client.get('/api/allan').json() == [run]
        path = '/api/allan/' + run['id'] + '/'
        report = client.get(path+'report.json').json()
        assert yaml.safe_load(client.get(path+'imu.yaml').text) == report['parameters']
        assert client.get(path+'allan.csv').status_code == 200
        assert client.get(path+'capture.json').status_code == 404
        assert client.get('/api/allan/unknown/report.json').status_code == 404


def test_cancellation_and_failure_release_the_device(tmp_path, monkeypatch):
    def capture(transport, folder, seconds, stop, progress):
        assert stop.wait(5)
        return {}

    monkeypatch.setattr('tide_configurator.allan.capture', capture)
    with TestClient(create_app(tmp_path)) as client:
        service = client.app.state.console
        connect(service)
        client.post('/api/allan/start', json={'minutes': 1})
        client.post('/api/allan/stop')
        wait_for_state(client, 'cancelled')
        assert not service.allan.collecting
        monkeypatch.setattr('tide_configurator.allan.capture', MagicMock(side_effect=OSError('IIO busy')))
        client.post('/api/allan/start', json={'minutes': 1})
        assert wait_for_state(client, 'failed')['error'] == 'IIO busy'
        assert not service.allan.collecting and not service.allan.history()
