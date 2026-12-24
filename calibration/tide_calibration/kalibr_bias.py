"""Stereo Kalibr entry point, mounted read-only in the pinned Noetic image."""
import runpy
import sys

import numpy as np


def median_bias(imu):
    """Sample the optimized measurement-domain splines at valid IMU timestamps."""
    accel = imu.accelBiasDv.spline()
    gyro = imu.gyroBiasDv.spline()
    start = max(accel.t_min(), gyro.t_min())
    end = min(accel.t_max(), gyro.t_max())
    times = (sample.stamp.toSec() + imu.timeOffset for sample in imu.imuData)
    times = [t for t in times if start < t < end]
    if not times:
        raise ValueError('No IMU samples within the optimized bias splines')

    def median(spline):
        values = np.asarray([spline.evalD(t, 0) for t in times], dtype=float)
        if values.shape != (len(times), 3) or not np.isfinite(values).all():
            raise ValueError('Invalid Kalibr IMU bias samples')
        return np.median(values, axis=0).tolist()

    return median(accel), median(gyro), len(times)


def main():
    # Match the solver import order for the native sparse backend.
    import sm  # noqa: F401
    import kalibr_common as kc
    import kalibr_imu_camera_calibration as icc

    class StereoCalibrator(icc.IccCalibrator):
        def saveImuSetParametersYaml(self, resultFile):
            imu, = self.ImuList
            params = imu.getImuConfig()
            data = params.getYamlDict()
            accel, gyro, count = median_bias(imu)
            data['accelerometers']['bias'] = accel
            data['gyroscopes']['bias'] = gyro
            data['bias_samples'] = count
            result = kc.ImuSetParameters(resultFile, True)
            result.addImuParameters(imu_parameters=params)
            result.writeYaml(resultFile)

    # The pinned CLI imports IccCalibrator from this package. Only this
    # process's YAML writer changes. Optimization and reports stay upstream.
    icc.IccCalibrator = StereoCalibrator
    sys.argv.pop(0)
    runpy.run_path(sys.argv[0], run_name='__main__')


if __name__ == '__main__':
    main()
