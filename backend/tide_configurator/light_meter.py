"""Fit real optical samples; export a periodic exposure-integration model."""
from datetime import datetime, timezone
import hashlib
from pathlib import Path

import numpy as np


SAMPLE = np.dtype([('stamp', '<u8'), ('luma', '<u2', (24,)), ('clipped', '<u2', (24,))])
MAX_BYTES = 8192 * SAMPLE.itemsize


def analyze(path: Path):
    raw = path.read_bytes()
    if not raw or len(raw) > MAX_BYTES or len(raw) % SAMPLE.itemsize:
        raise ValueError('测光数据长度无效，请重新测量')
    data = np.frombuffer(raw, dtype=SAMPLE)
    if len(data) < 150 or not data['stamp'][0] or np.any(data['stamp'][1:] <= data['stamp'][:-1]):
        raise ValueError('测光时间戳不完整或不递增')
    t = (data['stamp'] - data['stamp'][0]).astype(float) * 1e-9
    if not 1 <= t[-1] <= 30:
        raise ValueError('测光时长需要在 1–30 秒之间')
    rate = (len(t)-1)/t[-1]
    y = data['luma'].astype(float) * .01
    if np.any(y > 255) or np.any(data['clipped'] > 1000):
        raise ValueError('测光亮度数据越界')
    eligible = (y.mean(axis=0) >= 12) & (data['clipped'].mean(axis=0) < 50)
    if not eligible.any():
        raise ValueError('画面太暗或过曝，请对准灯光照亮的哑光表面后重新测光')
    trend_x = np.column_stack([np.ones_like(t), t-t.mean()])
    base = y-trend_x@np.linalg.lstsq(trend_x, y, rcond=None)[0]
    power = np.sum(base*base, axis=0)

    def fit(f, values=y, times=t):
        angle = 2*np.pi*f*times
        x = np.column_stack([np.ones_like(times), times-t.mean(), np.cos(angle), np.sin(angle)])
        beta = np.linalg.lstsq(x, values, rcond=None)[0]
        residual = values-x@beta
        quality = np.maximum(0, 1-np.sum(residual*residual, axis=0)/np.maximum(power, 1e-9))
        amplitude = np.hypot(beta[2], beta[3])
        return beta, quality, amplitude

    # A coarse multi-region scan locates the source; each region is then refined
    # independently so a bright moving reflection cannot mask a stable region.
    upper = min(400., .45*rate)
    if upper <= 40:
        raise ValueError('测光采样率不足以分析当前频闪频段')
    scores = np.zeros(24)
    frequencies = np.zeros(24)
    for f in np.arange(40., upper+.001, .25):
        _, q, a = fit(f)
        score = q*np.minimum(a, 12)*eligible
        better = score > scores
        scores[better], frequencies[better] = score[better], f
    selected = None
    for tile in np.argsort(scores)[::-1]:
        if scores[tile] <= 0:
            break
        center = frequencies[tile]
        best = None
        for f in np.arange(max(40., center-.3), min(upper, center+.3)+.0001, .002):
            beta, q, a = fit(f)
            score = q[tile]*min(a[tile], 12)
            if best is None or score > best[0]:
                best = (score, float(f), beta[:, tile], float(q[tile]), float(a[tile]))
        _, f, beta, q, a = best
        half = len(t)//2
        phases = []
        for cut in (slice(None, half), slice(half, None)):
            z = t[cut]
            x = np.column_stack([np.ones_like(z), z-t.mean(), np.cos(2*np.pi*f*z), np.sin(2*np.pi*f*z)])
            coefficients = np.linalg.lstsq(x, y[cut, tile], rcond=None)[0]
            phases.append(np.arctan2(coefficients[3], coefficients[2])/(2*np.pi))
        phase_difference = abs((phases[0]-phases[1]+.5) % 1-.5)
        if q >= .5 and a >= .8 and phase_difference <= .12:
            selected = (int(tile), f, beta, q, a)
            break
    if selected is None:
        raise ValueError('没有找到稳定的 40–400 Hz 频闪，请保持相机静止并重新测光')
    tile, frequency, fundamental, quality, amplitude = selected
    levels = y[:, tile]
    # Fit harmonics only below the sampling limit. Keep measured exposure in
    # the model so the browser can integrate another exposure analytically.
    harmonics = min(5, int(.45*rate/frequency))
    columns = [np.ones_like(t), t-t.mean()]
    for order in range(1, harmonics+1):
        columns += [np.cos(2*np.pi*frequency*order*t), np.sin(2*np.pi*frequency*order*t)]
    x = np.column_stack(columns)
    beta = np.linalg.lstsq(x, levels, rcond=None)[0]
    residual = levels-x@beta
    waveform_quality = max(0., 1-float(residual@residual)/max(float(power[tile]), 1e-9))
    model = dict(mean=float(beta[0]), cosine=[float(beta[2+2*k]) for k in range(harmonics)],
                 sine=[float(beta[3+2*k]) for k in range(harmonics)],
                 frequency_hz=frequency, measurement_exposure_ms=.4914)
    phase = np.arange(256)/256
    curve = np.full(256, model['mean'])
    for k in range(harmonics):
        curve += model['cosine'][k]*np.cos(2*np.pi*(k+1)*phase)+model['sine'][k]*np.sin(2*np.pi*(k+1)*phase)
    intervals = np.diff(t)
    missing = int(np.maximum(0, np.rint(intervals/np.median(intervals))-1).sum())
    return dict(created=datetime.now(timezone.utc).isoformat(), sampling_hz=float(rate),
                sample_count=len(t), duration_s=float(t[-1]), frequency_hz=frequency,
                period_ms=1000/frequency, fundamental_r2=quality, waveform_r2=waveform_quality,
                roi=tile, amplitude=amplitude, missing_edges=missing, resolution=[640, 32],
                sha256=hashlib.sha256(raw).hexdigest(), model=model,
                recommended_phase=float(phase[int(np.argmax(curve))]),
                samples=[[float(z*1000), float(value)] for z, value in zip(t, levels)],
                fit=[[float(z*1000/frequency), float(value)] for z, value in zip(phase, curve)])
