import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/lightModel.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { exposureAverage, simulateLight, displayEnvelope } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);
const model = { mean: 40, cosine: [12, 2], sine: [0, 1], frequency_hz: 100.057, measurement_exposure_ms: .4914 };

test("whole light periods integrate all harmonics to a constant at any frame rate", () => {
  for (const fps of [17.37, 50, 81.4]) {
    const result = simulateLight(model, fps, 1000 / model.frequency_hz, .17, 4);
    assert.ok(result.peakToPeakPercent < 1e-8);
    assert.ok(Math.abs(result.mean - model.mean) < 1e-8);
  }
});
test("short exposure is constant at an exact submultiple, but nominal 50 fps has a slow beat", () => {
  assert.ok(simulateLight(model, model.frequency_hz / 2, 1, .31, 30).peakToPeakPercent < 1e-7);
  assert.ok(simulateLight(model, 50, 1, .31, 30).peakToPeakPercent > 40);
});
test("the measured exposure reproduces the fitted measured waveform", () => {
  const phase = .23;
  const expected = 40 + 12 * Math.cos(2*Math.PI*phase) + 2 * Math.cos(4*Math.PI*phase) + Math.sin(4*Math.PI*phase);
  assert.ok(Math.abs(exposureAverage(model, phase, .4914) - expected) < 1e-10);
});
test("invalid exposure/frame combinations and non-finite values are rejected", () => {
  for (const args of [[100, 20, 0, 2], [0, 1, 0, 2], [50, NaN, 0, 2], [50, 1, 0, 61]])
    assert.throws(() => simulateLight(model, ...args));
});
test("display downsampling preserves narrow brightness extrema", () => {
  const points = Array.from({ length: 10000 }, (_, i) => ({ x: i, y: i === 2017 ? 150 : i === 9083 ? -40 : 20 }));
  const display = displayEnvelope(points);
  assert.ok(display.length < 1250);
  assert.equal(Math.max(...display.map(p => p.y)), 150);
  assert.equal(Math.min(...display.map(p => p.y)), -40);
});
