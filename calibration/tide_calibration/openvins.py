"""Export the Nano's one-camera Kalibr solution in OpenVINS format."""
import json
import zipfile

import numpy as np

from .schurvins import positive, transform, vector


CONFIG_FILES = ('kalibr_imucam_chain.yaml', 'kalibr_imu_chain.yaml')
ARCHIVE = 'openvins-calibration.zip'


def write_config(chain, imu_document, output):
    if set(chain) != {'cam0'}:
        raise ValueError('Nano calibration must contain exactly cam0')
    cam = chain['cam0']
    if cam['resolution'] != [640, 400] or cam['camera_model'] != 'pinhole' or cam['distortion_model'] not in ('radtan', 'equidistant'):
        raise ValueError('Expected Nano pinhole calibration recorded in native 640x400 mode')
    intrinsics = vector(cam['intrinsics'], 4, 'cam0 intrinsics')
    if np.any(intrinsics[:2] <= 0):
        raise ValueError('Focal lengths must be positive')
    distortion = vector(cam['distortion_coeffs'], 4, 'cam0 distortion')
    t_cam_imu = transform(cam['T_cam_imu'], 'T_cam_imu')
    shift = float(cam['timeshift_cam_imu'])
    if not np.isfinite(shift) or abs(shift) > 1:
        raise ValueError('Invalid camera-IMU time shift')
    camera = dict(camera_model='pinhole', distortion_model=cam['distortion_model'],
                  intrinsics=intrinsics.tolist(), distortion_coeffs=distortion.tolist(), resolution=cam['resolution'],
                  timeshift_cam_imu=shift, T_imu_cam=np.linalg.inv(t_cam_imu).tolist(), rostopic='/cam0/image_raw')

    imu = imu_document.get('imu0', imu_document)
    if (imu.get('model') != 'scale-misalignment' or float(imu.get('time_offset', 0)) != 0 or
            not np.allclose(transform(imu.get('T_i_b', np.eye(4)), 'T_i_b'), np.eye(4), atol=1e-8, rtol=0)):
        raise ValueError('Expected raw LSM6DSO SI axes and a scale-misalignment Kalibr solution')
    ma = np.asarray(imu['accelerometers']['M'], dtype=float)
    mw = np.asarray(imu['gyroscopes']['M'], dtype=float)
    for values in (ma, mw):
        if (values.shape != (3, 3) or not np.isfinite(values).all() or
                not np.allclose(values, np.tril(values), atol=1e-8, rtol=0) or
                np.any(np.diag(values) <= 0) or np.linalg.cond(values) > 1e4):
            raise ValueError('OpenVINS Kalibr scale matrices must be finite nonsingular lower triangular matrices')
    rotation = np.eye(4)
    rotation[:3, :3] = imu['gyroscopes']['C_gyro_i']
    rotation = transform(rotation, 'C_gyro_i')[:3, :3]
    if not np.allclose(imu['gyroscopes']['A'], np.zeros((3, 3)), atol=1e-8, rtol=0):
        raise ValueError('Expected zero gyroscope acceleration sensitivity for scale-misalignment')
    options = {key: positive(imu[key], key) for key in (
        'accelerometer_noise_density', 'accelerometer_random_walk', 'gyroscope_noise_density',
        'gyroscope_random_walk', 'update_rate')}
    options.update(model='kalibr', rostopic='/imu0', time_offset=0.0, T_i_b=np.eye(4).tolist(),
                   Tw=mw.tolist(), Ta=ma.tolist(), R_IMUtoGYRO=rotation.tolist(),
                   R_IMUtoACC=np.eye(3).tolist(), Tg=np.zeros((3, 3)).tolist())
    for filename, section, values in ((CONFIG_FILES[0], 'cam0', camera), (CONFIG_FILES[1], 'imu0', options)):
        lines = [f'  {name}: {json.dumps(value, allow_nan=False)}\n' for name, value in values.items()]
        (output / filename).write_text('%YAML:1.0\n\n' + f'{section}:\n' + ''.join(lines))
    with zipfile.ZipFile(output / ARCHIVE, 'x', compression=zipfile.ZIP_DEFLATED) as archive:
        for name in (*CONFIG_FILES, 'camera.conf'):
            if (output / name).is_file():
                archive.write(output / name, name)
    return {'live_camera_time_offset_ns': round(shift * 1e9)}, [shift]
