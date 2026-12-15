"""Overlapping Allan deviation of the Nano's two independent IIO rate streams."""

import csv
import math
import numpy as np
import yaml

from .pipeline import NOISE_KEYS, noise_config

SCAN = np.dtype([('xyz', '<i2', (3,)), ('padding', 'V2'), ('ns', '<i8')])
SENSORS = {'gyro': 'gyroscope', 'accel': 'accelerometer'}


def deviation(values, segments, factors):
    """Pool adjacent m-sample means, never crossing a gap. Bound temporary memory."""
    sums = np.empty(len(values) + 1)
    sums[0] = 0
    np.cumsum(values, dtype=np.float64, out=sums[1:])
    result = []
    for m in factors:
        total = 0.
        count = 0
        for start, stop in segments:
            for i in range(start, stop - 2*m + 1, 262144):
                j = min(stop - 2*m + 1, i + 262144)
                delta = sums[i+2*m:j+2*m] - 2*sums[i+m:j+m] + sums[i:j]
                total += np.square(delta).sum()
                count += j - i
        result.append(math.sqrt(total / (2 * count)) / m)
    return np.asarray(result)


def fit(taus, dev, walk):
    """Same conservative slope and residual criteria as scripts/calibration/kalibr/allan.py."""
    slope = .5 if walk else -.5
    valid = np.isfinite(dev) & (dev > 0)
    if not valid.any():
        return None
    if walk:
        valid &= (taus >= 1) & (taus > taus[np.argmin(np.where(valid, dev, np.inf))])
    else:
        valid &= (taus >= .02) & (taus <= 1)
    x, y = np.log10(taus[valid]), np.log10(dev[valid])
    best = None
    for i in range(len(x)):
        for j in range(len(x), i+4, -1):
            span = x[j-1] - x[i]
            if span < .5 or (best and span < best[0]):
                break
            xs, ys = x[i:j], y[i:j]
            centered = xs - xs.mean()
            measured = float(centered @ (ys - ys.mean()) / (centered @ centered))
            residual = ys - slope * xs
            rms = float(residual.std())
            if abs(measured - slope) <= .15 and rms <= .06:
                coefficient = 10. ** float(residual.mean()) * (math.sqrt(3.) if walk else 1.)
                candidate = (span, -rms, dict(value=coefficient, start=10.**float(xs[0]),
                                              end=10.**float(xs[-1]), slope=measured, rms=rms))
                if not best or candidate[:2] > best[:2]:
                    best = candidate
                break
    return best[2] if best else None


def effective_walk(taus, dev, density):
    """Match the long-tau variance when a +1/2 slope is unresolved.

    Assign excess variance to the two-term Kalibr model. Other slow
    processes can contribute, so this is not an identification of bias walk.
    """
    tail = taus >= max(1., taus[-1] / math.sqrt(10.))
    x, y = taus[tail], dev[tail]
    if len(x) < 5 or not np.all(np.isfinite(y) & (y > 0)):
        return None
    # ADEV² = N²/tau + K²*tau/3. Keep negative residuals in the
    # median so a few positive fluctuations cannot create a walk term.
    k2 = float(np.median(3 * (y**2 - density**2 / x) / x))
    if not math.isfinite(k2) or k2 <= 0:
        return None
    slope = float(np.polyfit(np.log10(x), np.log10(y), 1)[0])
    return dict(value=math.sqrt(k2), start=float(x[0]), end=float(x[-1]),
                slope=slope, method='effective_tail')


def analyze_sensor(path, scale, sensor):
    if path.stat().st_size % SCAN.itemsize or path.stat().st_size < 10 * 200 * SCAN.itemsize:
        raise ValueError('静置样本不足，请连续采集至少 10 秒')
    if not math.isfinite(scale) or scale <= 0:
        raise ValueError('IIO 量程系数无效')
    data = np.memmap(path, mode='r', dtype=SCAN)
    stamps = data['ns']
    if stamps[0] <= 0:
        raise ValueError('IMU 时间戳无效')
    intervals = np.diff(stamps)
    dt = float(np.median(intervals)) * 1e-9
    if not 1/218 <= dt <= 1/198 or intervals.min() < 0:
        raise ValueError('IMU 时间戳异常或采样频率偏离 208 Hz')
    breaks = np.flatnonzero(np.abs(intervals * (1e-9/dt) - 1) > .2) + 1
    del intervals
    if len(breaks) > len(data) * .01:
        raise ValueError('IMU 时间戳不连续过多，请检查连接后重试')
    bounds = [0, *breaks.tolist(), len(data)]
    segments = list(zip(bounds, bounds[1:]))
    longest = max(b-a for a, b in segments)
    block = round(1/dt)
    if longest < 2*block:
        raise ValueError('缺少连续的静止样本')
    # Count support across segments without throwing away long taus after an isolated gap.
    lengths = np.diff(bounds)
    candidates = np.unique(np.geomspace(1, min(longest // 2, len(data) // 20), 90).astype(int))
    factors = [int(m) for m in candidates if (lengths // (2*m)).sum() >= 10]
    factors = np.asarray(factors)
    taus = factors * dt
    axes = []
    warnings = []
    name = '陀螺仪' if sensor == 'gyro' else '加速度计'
    if len(breaks):
        warnings.append(f'{name}有 {len(breaks)} 处采样间隔异常，已分段计算。')
    motion = clipped = False
    center = []
    for axis in data['xyz'].T:
        clipped |= bool(axis.min() <= -32768 or axis.max() >= 32767)
        means = np.concatenate([axis[a:a+(b-a)//block*block].reshape(-1, block).mean(axis=1)
                                for a, b in segments if b-a >= block])
        center.append(float(means.mean())*scale)
        motion |= bool(np.ptp(means)*scale > (.02 if sensor == 'gyro' else .2))
        dev = deviation(axis, segments, factors)*scale
        axes.append(dict(deviation=dev.tolist(), white=fit(taus, dev, False), walk=fit(taus, dev, True)))
    magnitude = np.linalg.norm(center)
    if (sensor == 'gyro' and magnitude > .1) or (sensor == 'accel' and abs(magnitude - 9.80665) > .5):
        motion = True
    if clipped:
        warnings.append(f'{name}出现量程饱和，请检查设备是否静止。')
    if motion:
        warnings.append(f'{name}的静置均值或波动异常，请检查运动、温漂和量程。')
    duration = float(stamps[-1] - stamps[0])*1e-9
    estimated = []
    if not motion and not clipped and duration >= 3600 and all(a['white'] for a in axes):
        for label, axis in zip('XYZ', axes):
            if axis['walk'] is None:
                axis['walk'] = effective_walk(taus, np.asarray(axis['deviation']), axis['white']['value'])
                if axis['walk']:
                    estimated.append(label)
    if estimated:
        warnings.append(f"{name} {'、'.join(estimated)} 轴未通过随机游走拟合，采用长时方差估算等效值，可能包含温漂等影响。")
    return dict(samples=len(data), seconds=duration, rate=1/dt, scale=scale, gaps=len(breaks),
                tau=taus.tolist(), axes=axes, warnings=warnings, valid=not motion and not clipped,
                estimated_walk_axes=estimated)


def analyze(folder, scales):
    sensors = {sensor: analyze_sensor(folder / (sensor+'.bin'), scales[sensor], sensor)
               for sensor in SENSORS}
    warnings = []
    parameters = {'rostopic': '/imu0', 'update_rate': round(sensors['gyro']['rate'], 3)}
    if min(s['seconds'] for s in sensors.values()) < 3600:
        warnings.append('采样不足 1 小时，长时随机游走估计仅供初步检查。')
    for sensor, prefix in SENSORS.items():
        stream = sensors[sensor]
        warnings.extend(stream['warnings'])
        for component, suffix in [('white', 'noise_density'), ('walk', 'random_walk')]:
            fits = [axis[component] for axis in stream['axes']]
            if all(fits) and stream['valid']:
                parameters[prefix+'_'+suffix] = max(f['value'] for f in fits)
    complete = all(key in parameters for key in NOISE_KEYS)
    provisional = any(s['estimated_walk_axes'] for s in sensors.values())
    if not complete:
        warnings.append('六轴拟合未全部通过，暂不生成 IMU 参数。请保持静止、稳定温度并延长采样。')
    with (folder / 'allan.csv').open('w', newline='') as output:
        writer = csv.writer(output)
        writer.writerow(['sensor', 'tau_s', 'x', 'y', 'z'])
        for sensor, stream in sensors.items():
            for row in zip(stream['tau'], *(axis['deviation'] for axis in stream['axes'])):
                writer.writerow([sensor, *row])
    if complete:
        path = folder / 'imu.yaml'
        note = ('# Provisional LSM6DSO model. Some bias walks use excess long-term variance.\n'
                '# See estimated_walk_axes in report.json before use.\n' if provisional else '')
        path.write_text(note + yaml.safe_dump(parameters, sort_keys=False))
        noise_config(path, camera_count=1)
    return dict(sensors=sensors, parameters=parameters, complete=complete, provisional=provisional,
                warnings=warnings)
