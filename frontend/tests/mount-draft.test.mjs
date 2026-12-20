import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import ts from "typescript";

const source = readFileSync(new URL("../src/mountDraft.ts", import.meta.url), "utf8");
const compiled = ts.transpileModule(source, { compilerOptions: { module: ts.ModuleKind.ESNext, target: ts.ScriptTarget.ES2022 } }).outputText;
const { rememberMount, restoreMount } = await import(`data:text/javascript;base64,${Buffer.from(compiled).toString("base64")}`);

const values = new Map();
Object.defineProperty(globalThis, "localStorage", { value: {
  getItem: key => values.get(key), setItem: (key, value) => values.set(key, value), removeItem: key => values.delete(key),
}});
const saved = { output_frame: "frd", mount_rpy_deg: [0, 0, 0], mavlink: null };
const draft = { output_frame: "flu", mount_rpy_deg: [1, -90, 3], mavlink: { baud: 115200 } };

test("restore draft angles on this device only, keeping switches from the board", () => {
  assert.equal(rememberMount("A", saved, draft), true);
  assert.deepEqual(restoreMount("A", saved), { ...draft, mavlink: null });
  assert.equal(restoreMount("B", saved), saved);
  rememberMount("A", draft);
  assert.equal(restoreMount("A", saved), saved);
});

test("a new board setting invalidates a pending draft", () => {
  rememberMount("A", saved, draft);
  const newer = { ...saved, mount_rpy_deg: [0, 0, 15] };
  assert.equal(restoreMount("A", newer), newer);
  assert.equal(restoreMount("A", saved), saved);
});
