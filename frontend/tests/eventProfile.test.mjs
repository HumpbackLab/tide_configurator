import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/eventProfile.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { eventProfile, eventMessage } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

test("only event UVC profiles expose event actions", () => {
  for (const name of ["events210", "events50"]) {
    assert.equal(eventProfile("uvc", name), name);
    assert.equal(eventProfile("vio", name), undefined);
    assert.equal(eventProfile("none", name), undefined);
  }
  for (const name of ["400p210", "400p50-ae", "480p180", undefined])
    assert.equal(eventProfile("uvc", name), undefined);
});

test("events210 reports fixed exposure only after the switch completes", () => {
  const message = phase_status => eventMessage({ live_profile: "events210", phase_status }, "events210");
  assert.match(message("idle"), /210 fps.*固定曝光/);
  assert.match(message("measuring"), /切换/);
  for (const state of ["failed", "fallback", "locked", "measuring"])
    assert.doesNotMatch(message(state), /已启动|测光|锁相|自动曝光/);
  assert.match(eventMessage({ live_profile: "", phase_status: "failed" }, "events210"), /启动失败/);
});

test("actual event stream and draft remain distinct", () => {
  assert.match(eventMessage({ live_profile: "events50", phase_status: "locked" }, "events210"), /50 fps.*已锁相/);
  assert.match(eventMessage({ live_profile: "events50", phase_status: "fallback" }, "events50"), /自动曝光/);
  assert.match(eventMessage({ live_profile: "events210", phase_status: "idle" }, "events50"), /210 fps/);
  assert.equal(eventMessage({ live_profile: "400p210", phase_status: "idle" }, "events210"), undefined);
});
