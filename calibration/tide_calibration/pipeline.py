"""One-pass orchestration using local modules and a single shared bag."""
import hashlib
import json
import math
from pathlib import Path
import shutil

import yaml

from . import openvins, recording, prepared as preparation
from .kalibr import Runtime
from .report import summarize
from .schurvins import write_config

NOISE_KEYS = ('update_rate', 'accelerometer_noise_density', 'accelerometer_random_walk',
              'gyroscope_noise_density', 'gyroscope_random_walk')


def save_json(path, value):
    temporary = path.with_suffix('.tmp')
    temporary.write_text(json.dumps(value, indent=2, allow_nan=False) + '\n')
    temporary.replace(path)


def sha256(path):
    digest = hashlib.sha256()
    with path.open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def noise_config(path, camera_count=2, *, nominal_rate=None):
    document = yaml.safe_load(path.read_text())
    if not isinstance(document, dict):
        raise ValueError('IMU noise configuration must be a mapping')
    result = {'rostopic': '/imu0'}
    for key in NOISE_KEYS:
        value = document.get(key)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f'IMU {key} must be a measured positive finite number (not null)')
        result[key] = value
    if nominal_rate is None:
        nominal_rate = 208 if camera_count == 1 else 200
    if abs(result['update_rate'] - nominal_rate) > 10:
        raise ValueError(f'Expected IMU sampling near {nominal_rate} Hz')
    return result


def check_target(path):
    target = yaml.safe_load(path.read_text())
    if not isinstance(target, dict) or target.get('target_type') != 'aprilgrid':
        raise ValueError('Target must be an AprilGrid YAML')
    for key in ('tagRows', 'tagCols'):
        value = target.get(key)
        if type(value) is not int or value < 1:
            raise ValueError(f'Target {key} must be a positive integer')
    for key in ('tagSize', 'tagSpacing'):
        value = target.get(key)
        if (isinstance(value, bool) or not isinstance(value, (int, float))
                or not math.isfinite(value) or value <= 0):
            raise ValueError(f'Target {key} must be a positive finite number')

def calibrate(source, output, imu, target, lens, prepared=None):
    source = source.resolve(strict=True)
    output = output.resolve()
    imu = imu.resolve(strict=True)
    target = target.resolve(strict=True)
    if source == output or source in output.parents or output in source.parents:
        raise ValueError('Output must be outside the input recording')
    if output.exists():
        raise ValueError(f'Output already exists; choose a new directory: {output}')
    meta, _ = recording.metadata(source)
    camera_count = recording.camera_count(meta)
    nominal_rate = recording.nominal_imu_rate(meta)
    noise = noise_config(imu, nominal_rate=nominal_rate)
    check_target(target)
    runtime = Runtime()
    runtime.preflight()
    # Check host dependencies before creating a result directory or exporting a large bag.
    import numpy  # noqa: F401
    import zstandard  # noqa: F401
    import rosbags.rosbag1  # noqa: F401
    print('[1/4] Prepare validated, hashed acquisition-time ROS1 bag', flush=True)
    output.mkdir()
    (output / 'INCOMPLETE').write_text('Calibration in progress\n')
    manifest = dict(source=str(source), lens=lens, imu_model='scale-misalignment',
                    status='running', stage='export', quality='requires_review', camera_count=camera_count)
    try:
        def progress(value):
            manifest['progress'] = value
            save_json(output / 'calibration.json', manifest)
        save_json(output / 'calibration.json', manifest)
        prepared_result = preparation.prepare(source, prepared, progress)
        capture = prepared_result['report']
        if camera_count == 1 and capture['resolution'] != [640, 400]:
            raise ValueError('Nano OpenVINS calibration requires native 640x400 recordings')
        if capture['pairs'] < 20:
            raise ValueError('At least 20 captured frame sets are required')
        for src, name in ((imu, 'imu-original.yaml'), (target, 'target.yaml'),
                          (source / 'metadata.yaml', 'capture-metadata.yaml')):
            shutil.copyfile(src, output / name)
        (output / 'imu.yaml').write_text(yaml.safe_dump(noise, sort_keys=False))
        for name in ('camera-config.yaml', 'imu-source.yaml', 'camera.conf'):
            if (source / name).is_file():
                shutil.copyfile(source / name, output / name)
        manifest['input_sha256'] = prepared_result['input_sha256']
        manifest['preparation_reused'] = prepared_result['cached']
        manifest['configuration_sha256'] = {name: sha256(output / name)
                                            for name in ('imu-original.yaml', 'imu.yaml', 'target.yaml')}
        manifest['code_sha256'] = {p.name: sha256(p) for p in sorted(Path(__file__).parent.glob('*.py'))}
        manifest['image_id'] = runtime.image
        save_json(output / 'container-image.json', runtime.image_info)
        save_json(output / 'calibration.json', manifest)
        preparation.materialize(prepared_result, output / 'dataset.bag', progress)
        save_json(output / 'capture.json', capture)
        print('[2/4] Calibrate cameras', flush=True)
        manifest['stage'] = 'cameras'
        save_json(output / 'calibration.json', manifest)
        if camera_count == 1:
            runtime.solve(output, 'cameras', lens, camera_count=1)
        else:
            runtime.solve(output, 'cameras', lens)
        print('[3/4] Calibrate camera–IMU with scale-misalignment', flush=True)
        manifest['stage'] = 'imucam'
        save_json(output / 'calibration.json', manifest)
        runtime.solve(output, 'imucam', lens)
        print('[4/4] Export VIO configuration and summarize results', flush=True)
        manifest['stage'] = 'summary'
        save_json(output / 'calibration.json', manifest)
        chain = yaml.safe_load((output / 'dataset-camchain-imucam.yaml').read_text())
        imu_result = yaml.safe_load((output / 'dataset-imu.yaml').read_text())
        if camera_count == 1:
            config, shifts = openvins.write_config(chain, imu_result, output)
        else:
            config, shifts = write_config(chain, imu_result, output / 'schurvins.yaml', nominal_rate=nominal_rate)
        manifest.update(summarize(output, lens, capture, config, shifts))
        manifest.update(status='complete', stage='complete')
        save_json(output / 'calibration.json', manifest)
        (output / 'INCOMPLETE').rename(output / 'COMPLETE')
    except (Exception, KeyboardInterrupt) as exc:
        for name in ('schurvins.yaml', openvins.ARCHIVE, *openvins.CONFIG_FILES):
            (output / name).unlink(missing_ok=True)
        manifest.update(status='failed', error=str(exc) or type(exc).__name__)
        save_json(output / 'calibration.json', manifest)
        raise
    artifact = openvins.ARCHIVE if camera_count == 1 else 'schurvins.yaml'
    print(f'Results: {output}\nReview: {output / "report.md"}\nConfiguration: {output / artifact}')
    return manifest
