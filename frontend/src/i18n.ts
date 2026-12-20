import { createContext, useContext } from "react";
import { english } from "./en";

export function languageFor(locale?: string) {
  return /^zh(?:[-_]|$)/i.test(locale ?? "") ? "zh-CN" : "en";
}

export type Language = ReturnType<typeof languageFor>;
export type MessageKey = keyof typeof english;

export function createI18n(language: Language) {
  function tr(key: MessageKey, ...values: (string | number | undefined)[]): string {
    const text = language === "en" ? english[key] : key;
    return values.length ? text.replace(/\{(\d+)\}/g, (_, i) => String(values[i] ?? "—")) : text;
  }

  function localizeMessage(text = ""): string {
    return language === "en" && text ? translateMessage(text) : text;
  }

  return { language, tr, localizeMessage };
}

export type I18n = ReturnType<typeof createI18n>;
export const initialI18n = createI18n(languageFor(globalThis.navigator?.language));
export const I18nContext = createContext(initialI18n);
export const useI18n = () => useContext(I18nContext);

const messages = new Map(Object.entries(english));

// Dynamic service messages may contain opaque device output, paths or chip names.
// Match only the known templates and leave their values untouched.
const templates: [RegExp, string][] = [
  [/^(.+) 数据流中断，请检查设备连接$/, "$1 stream interrupted. Check the device connection."],
  [/^(.+) 采集已?中断$/, "$1 sampling interrupted"],
  [/^(.+) 正被其他程序占用$/, "$1 is in use by another process"],
  [/^(.+) 缓冲区正在使用$/, "The $1 buffer is in use"],
  [/^不支持的 IIO 布局 (.+)$/, "Unsupported IIO layout for $1"],
  [/^找不到 LSM6DSO (.+)$/, "LSM6DSO $1 not found"],
  [/^(.+) 不支持此双目功能$/, "$1 does not support this stereo feature"],
  [/^(.+) 不支持 VIO$/, "$1 does not support VIO"],
  [/^自动曝光上限必须在 (\d+)\.\.50000 µs 之间$/, "Maximum exposure must be between $1 and 50000 µs"],
  [/^设备未确认双目模拟事件档 (.+)，请检查固件版本和 UVC 日志$/, "Device did not confirm stereo event profile $1. Check the firmware version and UVC log."],
  [/^板型 (.+) 需要 (.+)，设备报告 (.+)$/, "Board $1 requires $2. The device reported $3."],
  [/^安装包包含不安全或不属于 (.+) 的条目：(.+)$/, "Unsafe package entry or path outside $1: $2"],
  [/^(.+) 配置格式错误$/, "$1 has an invalid configuration format"],
  [/^(.+) 未知、重复或空的配置项：(.+)$/, "$1 has an unknown, duplicate or empty setting: $2"],
  [/^(.+) 缺少配置项：(.+)$/, "$1 is missing these settings: $2"],
  [/^(.+) 的 camera_count 必须为 1 或 2$/, "camera_count in $1 must be 1 or 2"],
  [/^(.+) 的 (.+) 必须是设备上的绝对路径$/, "$2 in $1 must be an absolute path on the device"],
  [/^(.+) 的 vio_config 必须位于 VIO 安装目录$/, "vio_config in $1 must be inside the VIO installation directory"],
  [/^(.+) 的 (default_host|imu_name) 无效$/, "Invalid $2 in $1"],
];

function translateMessage(text: string): string {
  const exact = messages.get(text);
  if (exact) return exact;
  const colon = text.indexOf("：");
  if (colon >= 0) {
    const prefix = messages.get(text.slice(0, colon + 1));
    if (prefix) return prefix + ": " + text.slice(colon + 1);
  }
  for (const [pattern, replacement] of templates) {
    if (pattern.test(text)) return text.replace(pattern, replacement);
  }
  const uvc = text.match(/^(请先.+启动 UVC )(.+)$/);
  if (uvc) {
    const action = messages.get(uvc[1]);
    const profile = messages.get(uvc[2]);
    if (action && profile) return action + profile;
  }
  const binary = text.match(/^安装包中的 (.+)（(.+)）$/);
  if (binary && messages.has(binary[1])) return messages.get(binary[1]) + " (" + binary[2] + ")";

  const warning = text.match(/^(陀螺仪|加速度计)(.+)$/);
  if (warning) {
    const sensor = messages.get(warning[1]);
    const gap = warning[2].match(/^有 (\d+) 处采样间隔异常，已分段计算。$/);
    if (gap) return `${sensor} sampling gaps: ${gap[1]}. Segments were analyzed separately.`;
    if (warning[2] === "出现量程饱和，请检查设备是否静止。")
      return `${sensor} saturated. Check that the device is stationary.`;
    if (warning[2] === "的静置均值或波动异常，请检查运动、温漂和量程。")
      return `Unexpected ${sensor?.toLowerCase()} mean or variation. Check motion, temperature drift and range.`;
    const axes = warning[2].match(/^ (.+) 轴未通过随机游走拟合，/);
    if (axes) return `${sensor} random walk fit failed for ${axes[1].replaceAll("、", ", ")}. Estimates from long-term variance may include temperature drift.`;
  }
  return text;
}
