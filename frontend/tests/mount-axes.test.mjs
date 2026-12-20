import { test } from "node:test";
import assert from "node:assert/strict";
import { Euler, Vector3 } from "three";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/mountAxes.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { mountAxes, vehicleAxes, mountChoices, boardView, directionName } =
  await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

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

test("forward roll moves the USB and SD openings, viewed from the lens side", () => {
  const options = mountChoices("机头", false);
  assert.deepEqual(options.map(o => [o.name, ...o.angles]), [
    ["上方", 0, 0, 0], ["右侧", 90, 0, 0], ["下方", 180, 0, 0], ["左侧", -90, 0, 0],
  ]);
  for (const { angles } of options) {
    const { forward, ports } = mountAxes(angles);
    const { rotation, vertical } = boardView(forward, ports);
    assert.equal(vertical, false);
    // Looking into the lenses reverses the vehicle's left and right.
    assert.ok(Math.abs(rotation + angles[0]) < 1e-8);
  }
  assert.deepEqual(mountChoices("下方", false)[0], { name: "机头", angles: [0, -90, 0] });
});

test("all 24 physical mounts round-trip with either image orientation", () => {
  const sides = { 机头: [1,0,0], 机尾: [-1,0,0], 左侧: [0,-1,0], 右侧: [0,1,0], 上方: [0,0,-1], 下方: [0,0,1] };
  for (const [facing, axis] of Object.entries(sides)) {
    const options = mountChoices(facing, false);
    assert.equal(new Set(options.map(o => o.name)).size, 4);
    for (const { name, angles } of options) {
      const edge = sides[name];
      assert.equal(edge.reduce((sum, v, i) => sum + v * axis[i], 0), 0);
      const flipped = mountChoices(facing, true).find(o => o.name === name);
      const { forward, ports } = mountAxes(angles);
      const inverted = mountAxes(flipped.angles, true);
      close(forward, axis);
      close(ports, edge);
      close(inverted.forward, axis);
      close(inverted.ports, edge);
      assert.equal(directionName(forward), facing);
      assert.equal(boardView(forward, ports).vertical, axis[2] !== 0);
    }
  }
  assert.equal(directionName(mountAxes([0, 45, 0]).forward), "");
  assert.equal(directionName(mountAxes([45, 0, 0]).ports), "");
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
