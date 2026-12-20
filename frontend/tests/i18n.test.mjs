import assert from "node:assert/strict";
import { test } from "node:test";
import { createServer } from "vite";

async function loadInterface(t, locale) {
  t.mock.getter(globalThis, "navigator", () => ({ language: locale }));
  const server = await createServer({
    configFile: false,
    server: { middlewareMode: true, hmr: false, watch: null },
    optimizeDeps: { noDiscovery: true },
  });
  t.after(() => server.close());
  const i18n = await server.ssrLoadModule("/src/i18n.ts");
  return {
    ...i18n, ...i18n.initialI18n,
    ...await server.ssrLoadModule("/src/en.ts"),
  };
}

test("Chinese language tags retain the Chinese UI and service messages", async t => {
  const { language, languageFor, tr, localizeMessage } = await loadInterface(t, "zh-Hant-TW");
  for (const tag of ["zh", "zh-CN", "zh_HK", "ZH-Hans-SG", "zh-TW"]) {
    assert.equal(languageFor(tag), "zh-CN");
  }
  assert.equal(language, "zh-CN");
  assert.equal(tr("连接你的 {0}", "TideSense"), "连接你的 TideSense");
  assert.equal(localizeMessage("SSH 连接失败：BadHostKeyException"), "SSH 连接失败：BadHostKeyException");
});

test("all other languages use English and preserve device values", async t => {
  const { language, languageFor, tr, localizeMessage } = await loadInterface(t, "ja-JP");
  for (const tag of ["en-GB", "ja-JP", "fr", "zhx", "", undefined]) {
    assert.equal(languageFor(tag), "en");
  }
  assert.equal(language, "en");
  assert.equal(tr("连接你的 {0}", "TideSense Nano"), "Connect your TideSense Nano");
  assert.equal(localizeMessage("请先连接设备"), "Connect a device first");
  assert.equal(localizeMessage("SSH 连接失败：BadHostKeyException"), "SSH connection failed: BadHostKeyException");
  assert.equal(localizeMessage("设备上没有可执行录制器：/mnt/数据/rec"), "Recorder missing or not executable on device: /mnt/数据/rec");
  assert.equal(localizeMessage("custom log: 设备"), "custom log: 设备");
  assert.equal(localizeMessage("机头"), "Forward");
  assert.match(localizeMessage("自动曝光上限必须在 10..50000 µs 之间"), /10 and 50000 µs/);
  assert.match(localizeMessage("请先停止 VIO 再启动 UVC 自动曝光"), /Stop VIO.*auto exposure/);
  assert.match(localizeMessage("陀螺仪有 2 处采样间隔异常，已分段计算。"), /Gyroscope sampling gaps: 2/);
});

test("every English translation retains its placeholders", async t => {
  const { english } = await loadInterface(t, "en-US");
  const placeholders = s => s.match(/\{\d+\}/g)?.sort() ?? [];
  for (const [key, value] of Object.entries(english)) {
    assert.ok(value.trim(), key);
    assert.doesNotMatch(value, /\p{Script=Han}/u, key);
    assert.deepEqual(placeholders(value), placeholders(key), key);
  }
});

test("switching languages updates existing messages without changing the startup preference", async t => {
  const { createI18n, initialI18n } = await loadInterface(t, "zh-CN");
  const en = createI18n("en");
  const zh = createI18n("zh-CN");
  const notice = "已保存，下次开机生效。";
  assert.equal(en.tr("切换语言"), "Switch language");
  assert.equal(en.localizeMessage(notice), "Saved. Changes take effect at the next boot.");
  assert.equal(zh.localizeMessage(notice), notice);
  assert.equal(initialI18n.language, "zh-CN");
});
