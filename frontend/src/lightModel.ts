export type LightModel = {
  mean: number;
  cosine: number[];
  sine: number[];
  frequency_hz: number;
  measurement_exposure_ms: number;
};
export type LightPoint = { x: number; y: number };

export function sinc(x: number): number {
  return Math.abs(x) < 1e-8 ? 1 : Math.sin(Math.PI * x) / (Math.PI * x);
}

// Center-of-exposure phase in cycles. Undo the metering exposure's modest
// attenuation before integrating the selected exposure; no point sampling.
export function exposureAverage(model: LightModel, phase: number, exposureMs: number): number {
  let value = model.mean;
  for (let k = 0; k < model.cosine.length; k++) {
    const order = k + 1;
    const measured = sinc(order * model.frequency_hz * model.measurement_exposure_ms / 1000);
    const chosen = sinc(order * model.frequency_hz * exposureMs / 1000);
    const angle = 2 * Math.PI * order * phase;
    value += (model.cosine[k] * Math.cos(angle) + model.sine[k] * Math.sin(angle)) * chosen / measured;
  }
  return Math.max(0, value);
}

export function simulateLight(model: LightModel, fps: number, exposureMs: number, phase: number, seconds: number) {
  if (![fps, exposureMs, phase, seconds].every(Number.isFinite) || fps <= 0 || fps > 240 ||
      exposureMs <= 0 || exposureMs > 1000 / fps + 1e-8 || seconds <= 0 || seconds > 60) {
    throw new Error("帧率、曝光时间或仿真时长无效");
  }
  const count = Math.floor(seconds * fps) + 1;
  const points: LightPoint[] = Array.from({ length: count }, (_, index) => ({
    x: index / fps,
    y: exposureAverage(model, phase + index * model.frequency_hz / fps, exposureMs),
  }));
  const mean = points.reduce((sum, point) => sum + point.y, 0) / count;
  const min = Math.min(...points.map(point => point.y));
  const max = Math.max(...points.map(point => point.y));
  const std = Math.sqrt(points.reduce((sum, point) => sum + (point.y - mean) ** 2, 0) / count);
  return { points, mean, min, max, peakToPeakPercent: mean > 1e-9 ? (max - min) / mean * 100 : 0,
    cvPercent: mean > 1e-9 ? std / mean * 100 : 0 };
}

// Preserve local extrema when a long simulation has more samples than pixels.
export function displayEnvelope(points: LightPoint[], limit = 1200): LightPoint[] {
  if (points.length <= limit) return points;
  const stride = Math.ceil(points.length / (limit / 2));
  const output: LightPoint[] = [points[0]];
  for (let i = 0; i < points.length; i += stride) {
    const slice = points.slice(i, i + stride);
    const low = slice.reduce((a, b) => a.y < b.y ? a : b);
    const high = slice.reduce((a, b) => a.y > b.y ? a : b);
    output.push(...[low, high].sort((a, b) => a.x - b.x));
  }
  output.push(points[points.length - 1]);
  return output;
}
