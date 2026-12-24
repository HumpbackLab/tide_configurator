"""Nano recording timestamps and the Kalibr-to-OpenVINS export contract."""
import struct
import zipfile
import zlib

import numpy as np
import pytest
import zstandard
from rosbags.rosbag1 import Reader
from rosbags.typesys import Stores, get_typestore
import yaml

from tide_calibration import openvins, recording
from tide_calibration.pipeline import calibrate


def mono_recording(folder, shared=False):
    folder.mkdir()
    start = 1_000_000_000
    frames = [i for i in range(21) if i != 4]
    with (folder / 'frames.bin').open('wb') as out:
        out.write(b'TIDESENSE_ZST_V1\n' if shared else recording.MONO_MAGIC)
        encode = zstandard.ZstdCompressor(write_checksum=True).compress if shared else zlib.compress
        for index in frames:
            stamp = start + index * 50_000_000
            header = recording.HEADER.pack(0x54444341, 1, 640, 400, index + 1, stamp, 0,
                                           index + 1 if shared else 2 * index + 2, 0, 1, 0)
            data = encode(header + (b'\x17' + bytes(639)) * 400)
            out.write(struct.pack('<I', len(data)) + data)
    times = list(range(start - 5_000_000, start + 1_010_000_000, 5_000_000))
    (folder / 'imu.csv').write_text(''.join(f'{t},0,0,0,0,0,9.81\n' for t in times))
    meta = dict(schema='tidesense-nano-dataset-v1', complete=True, pairs=len(frames),
                imu_samples=len(times), width=640, height=400, dropped_frames=1)
    if shared:
        meta.update(schema='tidesense-dataset-v3', camera_count=1, camera_gap_limit_ns=250000000,
                    dropped_queue_frames=1, dropped_capture_frames=0)
    (folder / 'metadata.yaml').write_text(yaml.safe_dump(meta))
    (folder / 'COMPLETE').touch()


def test_shared_recording_rejects_wrong_drop_counts(tmp_path):
    source = tmp_path / 'shared'
    mono_recording(source, True)
    meta = recording.metadata(source)[0]
    meta.update(dropped_queue_frames=0, dropped_capture_frames=1)
    (source / 'metadata.yaml').write_text(yaml.safe_dump(meta))
    with pytest.raises(ValueError, match='drop count'):
        recording.validate(source)


@pytest.mark.parametrize('shared', [True, False])
def test_mono_pipeline_emits_one_camera_bag_and_openvins_zip(tmp_path, monkeypatch, shared):
    source = tmp_path / 'mono'
    mono_recording(source, shared)
    (source / 'camera.conf').write_text('left_inverted=1\n')
    assert recording.validate(source)['dropped_camera_frames'] == 1
    noise_data = dict(update_rate=212.15, accelerometer_noise_density=.01, accelerometer_random_walk=.001,
                      gyroscope_noise_density=.001, gyroscope_random_walk=.0001)
    noise, target = tmp_path / 'imu.yaml', tmp_path / 'target.yaml'
    noise.write_text(yaml.safe_dump(noise_data))
    target.write_text('target_type: aprilgrid\ntagRows: 4\ntagCols: 6\ntagSize: 0.032\ntagSpacing: 0.3\n')
    transform = np.eye(4)
    transform[0, 3] = .015
    rotation = [[0., -1., 0.], [1., 0., 0.], [0., 0., 1.]]
    chain = {'cam0': dict(camera_model='pinhole', distortion_model='radtan', resolution=[640, 400],
                          intrinsics=[320., 321., 315., 199.], distortion_coeffs=[.1, 0., 0., 0.],
                          T_cam_imu=transform.tolist(), timeshift_cam_imu=-.003)}
    identity = np.eye(3).tolist()
    solve_calls = []

    def solve(self, output, stage, lens, camera_count=2):
        solve_calls.append((stage, camera_count))
        if stage == 'imucam':
            (output / 'dataset-camchain-imucam.yaml').write_text(yaml.safe_dump(chain))
            imu = dict(noise_data, model='scale-misalignment', accelerometers={'M': identity},
                       gyroscopes={'M': identity, 'C_gyro_i': rotation, 'A': np.zeros((3, 3)).tolist()})
            (output / 'dataset-imu.yaml').write_text(yaml.safe_dump({'imu0': imu}))
            (output / 'dataset-results-imucam.txt').write_text('Reprojection error (cam0) [px]: mean 0.1, median 0.1, std: 0.1\n')

    monkeypatch.setattr('tide_calibration.kalibr.Runtime.solve', solve)
    monkeypatch.setattr('tide_calibration.kalibr.Runtime.preflight', lambda self: None)
    output = tmp_path / 'result'
    result = calibrate(source, output, noise, target, 'wide', tmp_path / 'prepared')
    assert solve_calls == [('cameras', 1), ('imucam', 1)]
    assert result['status'] == 'complete' and (output / 'COMPLETE').exists()
    assert 'baseline_m' not in result
    with Reader(output / 'dataset.bag') as bag:
        assert {connection.topic for connection in bag.connections} == {'/cam0/image_raw', '/imu0'}
        camera = next(c for c in bag.connections if c.topic == '/cam0/image_raw')
        messages = list(bag.messages([camera]))
        assert len(messages) == 20
        assert messages[4][1] - messages[3][1] == 100_000_000
        store = get_typestore(Stores.ROS1_NOETIC)
        image = store.deserialize_ros1(messages[0][2], camera.msgtype)
        assert image.header.stamp.sec == 1 and image.header.stamp.nanosec == 0
        assert np.all(image.data == 23)
    with zipfile.ZipFile(output / openvins.ARCHIVE) as archive:
        assert set(archive.namelist()) == {*openvins.CONFIG_FILES, 'camera.conf'}
        generated = yaml.safe_load(archive.read(openvins.CONFIG_FILES[0]).decode().split('\n', 1)[1])
        assert generated['cam0']['T_imu_cam'][0][3] == -.015
        assert generated['cam0']['timeshift_cam_imu'] == -.003
