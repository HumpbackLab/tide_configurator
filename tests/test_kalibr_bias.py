"""Kalibr spline samples use the same measurement times as the residuals."""
from types import SimpleNamespace
from unittest.mock import Mock

import numpy as np
import pytest

from tide_calibration.kalibr_bias import median_bias


def imu_fixture():
    imu = SimpleNamespace(accelBiasDv=Mock(), gyroBiasDv=Mock(), timeOffset=0.5,
                          imuData=[Mock() for _ in range(7)])
    for index, sample in enumerate(imu.imuData):
        sample.stamp.toSec.return_value = index
    for dv, start, end in [(imu.accelBiasDv, 0.5, 5.5), (imu.gyroBiasDv, 1.5, 6.5)]:
        dv.spline.return_value.t_min.return_value = start
        dv.spline.return_value.t_max.return_value = end
    return imu


def test_bias_median_uses_common_open_interval_and_rejects_outliers():
    imu = imu_fixture()
    accel = imu.accelBiasDv.spline()
    gyro = imu.gyroBiasDv.spline()
    accel.evalD.side_effect = [[1., 2., 100.], [3., 200., -2.], [50., 1., -1.]]
    gyro.evalD.side_effect = [[.1, .2, .3], [.2, .4, .1], [.3, .1, .5]]
    assert median_bias(imu) == ([3., 2., -1.], [.2, .2, .3], 3)
    for spline in [accel, gyro]:
        assert [call.args for call in spline.evalD.call_args_list] == [(2.5, 0), (3.5, 0), (4.5, 0)]


def test_no_shared_spline_samples():
    imu = imu_fixture()
    imu.gyroBiasDv.spline().t_min.return_value = 5.5
    with pytest.raises(ValueError, match='No IMU samples'):
        median_bias(imu)


@pytest.mark.parametrize('invalid', [[1., 2.], [1., np.nan, 3.]])
def test_bad_samples_fail_before_median(invalid):
    imu = imu_fixture()
    imu.accelBiasDv.spline().evalD.return_value = [0., 0., 0.]
    imu.gyroBiasDv.spline().evalD.return_value = invalid
    with pytest.raises(ValueError, match='Invalid Kalibr IMU bias'):
        median_bias(imu)
