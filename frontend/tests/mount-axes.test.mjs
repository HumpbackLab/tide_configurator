import { test } from "node:test";
import assert from "node:assert/strict";
import { Euler, Vector3 } from "three";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/mountAxes.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { mountAxes, vehicleAxes } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

function close(actual, expected) {
  assert.ok(actual.every((v, i) => Math.abs(v - expected[i]) < 1e-10), `${actual} != ${expected}`);
}

test("the mounting presets show the optical axis and image top in vehicle FRD", () => {
  const front = mountAxes([0, 0, 0]);
  close(front.forward, [1, 0, 0]);
  close(front.up, [0, 0, -1]);
  const down = mountAxes([0, -90, 0]);
  close(down.forward, [0, 0, 1]);
  close(down.up, [1, 0, 0]);
});

test("combined rotations follow the board's ZYX convention", () => {
  for (const angles of [[30, -45, 60], [90, 0, 90], [180, 90, -180]]) {
    const rotation = new Euler(...angles.map(a => a * Math.PI / 180), "ZYX");
    const { forward, up } = mountAxes(angles);
    close(forward, new Vector3(1, 0, 0).applyEuler(rotation).toArray());
    close(up, new Vector3(0, 0, -1).applyEuler(rotation).toArray());
  }
});

test("incomplete and out-of-range mounting angles have no preview", () => {
  for (const angles of [[], ["", 0, 0], [0, 181, 0], [0, 0, NaN]]) assert.equal(mountAxes(angles), null);
});

test("the output frame flips both Y and Z while keeping the physical nose fixed", () => {
  const frd = vehicleAxes("frd");
  const flu = vehicleAxes("flu");
  assert.deepEqual(frd.map(a => a.name), ["X 机头", "Y 右", "Z 下"]);
  assert.deepEqual(flu.map(a => a.name), ["X 机头", "Y 左", "Z 上"]);
  assert.deepEqual(frd.map(a => a.axis), [[1, 0, 0], [0, 1, 0], [0, 0, 1]]);
  assert.deepEqual(flu.map(a => a.axis), [[1, 0, 0], [0, -1, 0], [0, 0, -1]]);
});
