import { createI18n, I18nContext, initialI18n, useI18n, type I18n, type MessageKey } from "./i18n";
import React, { useEffect, useRef, useState } from "react";
import { eventMessage, eventProfile, type EventProfile, type UvcPhaseStatus } from "./eventProfile";
import { createRoot } from "react-dom/client";
import {
  Activity,
  ArrowDownToLine,
  ArrowRight,
  ChevronDown,
  CircleHelp,
  Download,
  ExternalLink,
  FileText,
  FolderOpen,
  Grid2X2,
  KeyRound,
  Languages,
  LoaderCircle,
  Maximize2,
  Play,
  Plug,
  Radio,
  RefreshCw,
  Settings2,
  Square,
  Target,
  Upload,
  Waves,
  X,
} from "lucide-react";
import "./style.css";
import { VioOutputFields, VIO_IMAGE_QUALITY, type VioOutputs } from "./VioOutputs";
import { rememberMount, restoreMount } from "./mountDraft";
import { TargetBoard, type TargetSpec } from "./TargetBoard";
import { AllanPanel, type AllanState } from "./AllanPanel";
import { LightMeter } from "./LightMeter";

const VioTrajectory = React.lazy(async () => ({
  default: (await import("./VioTrajectory")).VioTrajectory,
}));

type Capture = {
  id: string;
  kind: string;
  remote?: string;
  local?: string;
  host?: string;
  status: string;
  created: string;
  pairs: number;
  elapsed: number;
  error: string;
  board_width_mm?: number;
  prepared?: string;
  preparation_error?: string;
  camera_count?: number;
  report?: { camera_count?: number; dropped_camera_pairs?: number; dropped_camera_frames?: number };
};
type Job = {
  id: string;
  camera_count?: number;
  config_sha256?: string;
  status: string;
  created: string;
  stage: string;
  lens: string;
  source: string;
  board_width_mm?: number;
  error: string;
  result?: {
    progress?: TransferProgress;
    preparation_reused?: boolean;
    baseline_m: number;
    camera_imu_shifts_s: number[];
    residuals: Record<string, { mean: number; unit: string }>;
    quality: string;
  };
};
type TransferProgress = {
  status: string; stage?: string; bytes: number; total: number; error?: string;
  speed_bps?: number; frames?: number; pairs?: number; cached?: boolean;
};
function transferLabel({ tr, localizeMessage }: I18n, t?: TransferProgress) {
  if (!t) return tr("取回电脑");
  const percent = t.total ? Math.min(100, Math.round(t.bytes / t.total * 100)) : 0;
  if (t.status === "failed") return localizeMessage(t.error) || tr("数据准备失败");
  if (t.status === "complete") return tr("校验、哈希与 bag 已准备好");
  if (t.stage === "recover") return tr("剔除损坏帧并另存副本 {0}%", percent);
  if (t.stage === "prepare") return tr("校验、哈希并生成 bag {0}% · {1}/{2}", percent, t.frames || 0, t.pairs || "—");
  if (t.stage === "bag") return tr("准备 bag {0}%", percent);
  return tr("下载 {0}% · {1} / {2}{3}", percent, size(t.bytes), size(t.total), t.speed_bps ? ` · ${size(t.speed_bps)}/s` : "");
}
function TransferStatus({ value }: { value: TransferProgress }) {
  const i18n = useI18n();
  const { tr } = i18n;
  const phase = value.stage === "download" ? 0 : value.status === "complete" ? 2 : 1;
  return <div className="transfer-status" role="status">
    <div className="transfer-stages">{[tr("下载"), tr("校验 · 哈希 · bag"), tr("数据就绪")].map((label, index) =>
      <span key={label} className={index <= phase ? "done" : ""}>{label}</span>)}</div>
    <progress max={100} value={value.total ? value.bytes / value.total * 100 : 0} />
    <small className={value.status === "failed" ? "inline-error" : ""}>{transferLabel(i18n, value)}</small>
  </div>;
}
type Snapshot = {
  allan?: AllanState;
  device_reconnecting?: boolean;
  device: {
    connected: boolean;
    board?: string;
    host?: string;
    kernel?: string;
    architecture?: string;
    model?: string;
    free_bytes?: number | null;
    fingerprint?: string;
    camera_count?: number;
    nano?: { preview_service: boolean; sensor_bound: boolean; accelerometer: boolean; gyroscope: boolean };
  };
  recorder?: {
    state: string;
    pairs: number;
    elapsed: number;
    error: string;
    output: string;
    exposure_max_us?: number;
  };
  frame?: { width: number; height: number; sequence: number; camera_mask?: number };
  preview_url?: string;
  vio?: Partial<VioOutputs> & { state: string; pid?: number; path?: string; config?: string; config_sha256?: string | null; log?: string; last_error?: string };
  vio_transfer?: { status: string; stage: string; bytes: number; total: number; error?: string; backup?: string };
  cpu_percent?: number | null;
  ros?: { connected: boolean; error: string };
  error: string;
  captures: Capture[];
  light_meter?: { state: string; stage: string };
  jobs: Job[];
  transfers: Record<
    string,
    TransferProgress
  >;
};
type Board = { id: string; model: string; default_host: string; camera_count: number };
const startupProfiles = {
  "events210": "高速双目模拟事件 · 640×400 @210 fps（RAW8 固定曝光）",
  "events50": "双目模拟事件 · 640×400 @50 fps（自动曝光＋灯光锁相）",
  "800p60": "1280×800 @60 fps",
  "400p40": "640×400 @40 fps",
  "400p50-ae": "640×400 @50 fps（防频闪档 & 自动曝光）",
  "480p180": "640×480 @180 fps",
  "400p210": "640×400 @210 fps",
} as const;
type StartupOptions = {
  program: "uvc" | "vio" | "none";
  uvc_profile: keyof typeof startupProfiles | "400p50-ae-lock";
};
type StartupStatus = StartupOptions & { uvc_state: "stopped" | "switching" | "active" };
type CameraOptions = {
  exposure_max_us: number;
  left_inverted: boolean;
  right_inverted: boolean;
};
type CameraSettings = CameraOptions & { source: "default" | "file" };
const uvcStatusPath = "/startup/uvc/phase-lock";

function uvcProfileMessage({ tr, localizeMessage }: I18n, status: UvcPhaseStatus | null, events?: EventProfile) {
  if (!status) return "";
  const event = eventMessage(status, events);
  if (event) return localizeMessage(event);
  if (status.live_profile === "400p50-ae-lock" && status.phase_status === "locked") return tr("锁相＋自动曝光已运行。");
  if (status.live_profile === "400p50-ae" && status.phase_status === "fallback") return tr("锁相未启动，当前使用普通自动曝光。");
  if (status.live_profile === "400p50-ae" && status.phase_status !== "measuring")
    return tr("50 fps 自动曝光已运行，曝光与增益随亮度调整，启用 50 Hz 自动防频闪。");
  const current = status.live_profile
    ? startupProfiles[status.live_profile as keyof typeof startupProfiles] ?? status.live_profile
    : "";
  switch (status.phase_status) {
    case "measuring": return tr("正在启动 50 fps 自动曝光，USB 可能短暂重连。");
    case "locked":
      return status.live_profile === "400p50-lock" ? tr("50 fps 短曝光锁相已启动（约 0.49 ms）。") : "";
    case "fallback":
      return current ? tr("自动曝光启动失败，当前档位为 {0}。", localizeMessage(current)) : tr("自动曝光启动失败，当前 UVC 已停止。");
    case "failed": return tr("自动曝光启动失败，请查看设备 UVC 日志。");
    default: return current ? tr("当前运行档位为 {0}。", localizeMessage(current)) : "";
  }
}
const empty: Snapshot = {
  device: { connected: false },
  error: "",
  captures: [],
  jobs: [],
  transfers: {},
};
const tabs = [
  ["calibration", "相机标定", Target],
  ["allan", "IMU 标定", Waves],
  ["dataset", "数据录制", FolderOpen],
  ["vio", "VIO 部署", Activity],
  ["startup", "设置", Settings2],
  ["results", "标定记录", FileText],
] as const;
const statusNames: Record<string, MessageKey> = {
  preparing: "准备录制",
  warming: "采集启动中",
  preview: "预览中",
  recording: "正在录制",
  finalizing: "正在保存",
  complete: "已完成",
  failed: "失败",
  cancelled: "已取消",
  interrupted: "已中断",
  replaced: "临时数据已替换",
  running: "运行中",
};
const stageNames: Record<string, MessageKey> = {
  preflight: "检查环境",
  export: "校验并导出数据",
  cameras: "相机参数求解",
  imucam: "相机–IMU 联合求解",
  summary: "导出配置与报告",
  complete: "求解完成",
};
const formatTime = (n = 0) =>
  `${Math.floor(n / 60)
    .toString()
    .padStart(2, "0")}:${Math.floor(n % 60)
    .toString()
    .padStart(2, "0")}`;
const size = (n = 0) =>
  n > 1e9 ? `${(n / 1e9).toFixed(1)} GB` : `${(n / 1e6).toFixed(1)} MB`;
async function api(path: string, body?: unknown, method: "GET" | "POST" | "DELETE" = "POST", signal?: AbortSignal) {
  const response = await fetch(`/api${path}`, {
    method,
    signal,
    ...(method === "POST" ? {
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify(body ?? {}),
    } : {}),
  });
  const result = await response.json();
  if (!response.ok)
    throw new Error(
      typeof result.detail === "string"
        ? result.detail
        : "请求参数有误，请检查输入",
    );
  return result;
}

function CameraView({ url, frame, cameraCount }: {
  url?: string; frame?: Snapshot["frame"]; cameraCount: number;
}) {
  const { tr } = useI18n();
  const [failed, setFailed] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const names = cameraCount === 1 ? ["OV9281"] : [tr("左目"), tr("右目")];
  useEffect(() => { setFailed(false); setAttempt(0); }, [url]);
  useEffect(() => {
    if (!failed || !url) return;
    const timer = setTimeout(() => { setFailed(false); setAttempt((n) => n + 1); }, 1500);
    return () => clearTimeout(timer);
  }, [failed, url]);
  return (
    <div className="camera-view mjpeg-view" style={{ aspectRatio: frame ? `${cameraCount * frame.width} / ${frame.height}` : 1.6 * cameraCount }}>
      {names.map((name, index) => <div key={name} className={`camera-label stereo-label-${index}`}>
        <span className="tiny-dot" />CAM {index}<span className="camera-name">{name}</span>
      </div>)}
      {url && !failed ? <img key={attempt} src={url} crossOrigin={cameraCount === 2 ? "anonymous" : undefined}
        alt={tr("相机实时画面")} onError={() => setFailed(true)} /> :
        <div className="camera-empty"><Target size={28} strokeWidth={1} />
          <p>{failed ? tr("预览连接中断") : tr("等待相机画面")}</p>
          <small>{failed ? tr("正在重新连接") : tr("连接设备并启动预览")}</small>
        </div>}
      {cameraCount === 2 && url && !failed && frame && [0, 1].map((index) =>
        !((frame.camera_mask ?? 3) & (1 << index)) &&
        <div key={index} className={`camera-unavailable camera-unavailable-${index}`} role="status">
          <Target size={24} strokeWidth={1} />
          <span>{index === 0 ? tr("左目无图") : tr("右目无图")}</span>
          <small>{tr("另一侧继续预览")}</small>
        </div>)}
      <div className="camera-footer"><span>{frame ? `${frame.width} × ${frame.height}${cameraCount === 2 ? tr(" / 目") : ""} · MONO8` : "OV9281 · MONO8"}</span></div>
    </div>
  );
}

function StartupPanel({ connected, blocked = false, onBusy, children }:
  { children: React.ReactNode; connected: boolean; blocked?: boolean; onBusy: (value: boolean) => void }) {
  const i18n = useI18n();
  const { tr, localizeMessage } = i18n;
  const [saved, setSaved] = useState<StartupStatus | null>(null);
  const [draft, setDraft] = useState<StartupOptions | null>(null);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const [readError, setReadError] = useState("");
  const [phase, setPhase] = useState<UvcPhaseStatus | null>(null);
  const wantsAuto = draft?.program === "uvc" && ["400p50-ae", "400p50-ae-lock"].includes(draft.uvc_profile);
  const selectedEvent = eventProfile(draft?.program, draft?.uvc_profile);
  const canStart = wantsAuto || !!selectedEvent;
  const lockEnabled = draft?.uvc_profile === "400p50-ae-lock";
  const savedTracked = saved?.program === "uvc" && ["events50", "events210", "400p50-ae", "400p50-ae-lock"].includes(saved.uvc_profile);
  const disabled = pending || blocked;
  useEffect(() => { onBusy(pending); return () => onBusy(false); }, [pending, onBusy]);

  useEffect(() => {
    if (!connected || disabled) return;
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      try {
        const data: StartupStatus = await api("/startup/settings", undefined, "GET", AbortSignal.timeout(10000));
        if (!active) return;
        setSaved(data);
        setDraft((current) => current ?? data);
        setReadError("");
      } catch (error) {
        if (active) setReadError(error instanceof DOMException && error.name === "TimeoutError"
          ? "读取设备设置超时，正在重试。" : String(error instanceof Error ? error.message : error));
      } finally {
        if (active) timer = setTimeout(refresh, 3000);
      }
    }
    refresh();
    return () => { active = false; clearTimeout(timer); };
  }, [connected, disabled]);

  useEffect(() => {
    if (!connected || disabled || (!canStart && !savedTracked)) return;
    let active = true;
    async function refresh() {
      try {
        const data: UvcPhaseStatus = await api(uvcStatusPath, undefined, "GET");
        if (active) setPhase(data);
      } catch {
        // The board can be briefly offline during USB re-enumeration.
      }
    }
    refresh();
    const timer = setInterval(refresh, 3000);
    return () => { active = false; clearInterval(timer); };
  }, [connected, disabled, canStart, savedTracked]);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (!draft) return;
    setPending(true);
    setMessage("");
    try {
      const { program, uvc_profile } = draft;
      const data: StartupStatus = await api("/startup/settings", { program, uvc_profile });
      setSaved(data);
      setDraft(data);
      setMessage("已保存，下次开机生效。");
      setError("");
    } catch (error) {
      setError(String(error instanceof Error ? error.message : error));
    } finally {
      setPending(false);
    }
  }

  async function startProfile() {
    setPending(true);
    setMessage("");
    setError("");
    setPhase({ live_profile: "", phase_status: "measuring" });
    try {
      const path = selectedEvent ? "/startup/uvc/apply/" + selectedEvent
        : "/startup/uvc/auto-exposure" + (lockEnabled ? "?phase_lock=true" : "");
      setPhase(await api(path));
    } catch (error) {
      setPhase(null);
      setError(String(error instanceof Error ? error.message : error));
    } finally {
      setPending(false);
    }
  }

  async function stopUvc() {
    setPending(true);
    setMessage("");
    try {
      await api("/startup/uvc/stop");
      setSaved((current) => current && { ...current, uvc_state: "switching" });
      setPhase(null);
      setMessage("正在停止 UVC，USB 网络可能短暂断开。");
      setError("");
    } catch (error) {
      setError(String(error instanceof Error ? error.message : error));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="panel startup-panel">
      <div className="panel-heading"><h2>{tr("开机启动")}</h2></div>
      <form onSubmit={save}>
        <div className="vio-panel-body startup-fields">
          {!connected && <p className="field-hint">{tr("连接设备后可以读取并修改开机设置。")}</p>}
          {connected && !draft && !readError && <p className="field-hint">{blocked ? tr("等待设备重新连接…") : tr("正在读取设备设置…")}</p>}
          {connected && draft && <>
            <label className="field">
              <span>{tr("启动程序")}</span>
              <select value={draft.program} disabled={disabled} onChange={(event) =>
                setDraft({ ...draft, program: event.target.value as StartupOptions["program"] })}>
                <option value="uvc">UVC</option>
                <option value="vio">VIO</option>
                <option value="none">{tr("None（不启动）")}</option>
              </select>
            </label>
            {draft.program === "uvc" && <label className="field">
              <span>{tr("UVC 档位（单目）")}</span>
              <select value={lockEnabled ? "400p50-ae" : draft.uvc_profile} disabled={disabled} onChange={(event) =>
                setDraft({ ...draft, uvc_profile: event.target.value as StartupOptions["uvc_profile"] })}>
                {Object.entries(startupProfiles).map(([key, label]) =>
                  <option key={key} value={key}>{localizeMessage(label)}</option>)}
              </select>
            </label>}
            {selectedEvent === "events210" && <p className="field-hint">
              {tr("每帧约 4.76 ms，使用固定曝光，不进行灯光锁相。建议使用明亮、稳定的光源。")}
            </p>}
            {wantsAuto && <label><input type="checkbox" checked={lockEnabled} disabled={disabled}
              onChange={(event) => setDraft({ ...draft, uvc_profile: event.target.checked ? "400p50-ae-lock" : "400p50-ae" })} /> {tr("启用灯光锁相（减轻画面忽明忽暗的“呼吸”现象）")}</label>}
            {wantsAuto && <details className="meter-fold">
              <summary>{tr("灯光测量与曝光仿真（可选）")}
                <span className="field-hint" style={{ display: "block", fontWeight: 400 }}>
                  {tr("可查看灯光频率、比较曝光效果。启动档位无需手动测光。")}
                </span>
              </summary>
              {children}
            </details>}
            {draft.program === "vio" && <p className="field-hint">{tr("开机使用「VIO 部署」中保存的输出配置。")}</p>}
          </>}
          {(error || (connected && !blocked && readError)) &&
            <p className="field-hint inline-error" role="alert">{localizeMessage(error || readError)}</p>}
          {message && <p className="field-hint" role="status">{localizeMessage(message)}</p>}
          {canStart && <p className="field-hint" role="status">{uvcProfileMessage(i18n, phase, selectedEvent)}</p>}
        </div>
        {connected && draft && <div className="vio-panel-footer">
          <button type="submit" className="button primary" disabled={disabled}>{tr("保存开机设置")}</button>
          {canStart && <button type="button" className="button light"
            disabled={disabled || saved?.uvc_state === "switching"} onClick={startProfile}>
            {tr("立即启动")} {selectedEvent === "events210" ? tr("210 fps 双目模拟事件")
              : selectedEvent === "events50" ? tr("50 fps 双目模拟事件")
              : lockEnabled ? tr("50 fps 锁相＋自动曝光") : tr("50 fps 自动曝光")}
          </button>}
          {saved?.uvc_state === "active" && <button type="button" className="button light" disabled={disabled} onClick={stopUvc}>
            <Square size={15} />{tr("停止当前 UVC")}
          </button>}
        </div>}
      </form>
    </section>
  );
}


function CameraSettingsPanel({ connected, blocked, activeExposure, singleCamera }:
  { connected: boolean; blocked: boolean; activeExposure?: number; singleCamera: boolean }) {
  const { tr, localizeMessage } = useI18n();
  const [saved, setSaved] = useState<CameraSettings | null>(null);
  const [exposure, setExposure] = useState("");
  const [leftInverted, setLeftInverted] = useState(false);
  const [rightInverted, setRightInverted] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState("");
  const [error, setError] = useState("");
  const exposureUs = Number(exposure);
  const minimumExposure = singleCamera ? 10 : 1;
  const validExposure = Number.isInteger(exposureUs) && exposureUs >= minimumExposure && exposureUs <= 50000;
  const disabled = !saved || pending || blocked;
  const changed = saved && (saved.exposure_max_us !== exposureUs ||
    saved.left_inverted !== leftInverted || (!singleCamera && saved.right_inverted !== rightInverted));

  useEffect(() => {
    if (!connected || blocked || saved) return;
    let active = true;
    api("/camera/settings", undefined, "GET", AbortSignal.timeout(10000))
      .then((data: CameraSettings) => {
        if (!active) return;
        setSaved(data);
        setExposure(String(data.exposure_max_us));
        setLeftInverted(data.left_inverted);
        setRightInverted(!singleCamera && data.right_inverted);
        setError("");
      })
      .catch((reason) => { if (active) setError(reason instanceof Error ? reason.message : String(reason)); });
    return () => { active = false; };
  }, [connected, blocked, saved, singleCamera]);

  async function save(event: React.FormEvent) {
    event.preventDefault();
    if (disabled || !changed || !validExposure) return;
    setPending(true);
    setMessage("");
    setError("");
    try {
      const options: CameraOptions = {
        exposure_max_us: exposureUs,
        left_inverted: leftInverted,
        right_inverted: !singleCamera && rightInverted,
      };
      const data: CameraSettings = await api("/camera/settings", options);
      setSaved(data);
      setMessage("已保存，下次启动采集时生效。");
    } catch (reason) {
      setError(String(reason instanceof Error ? reason.message : reason));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="panel startup-panel">
      <div className="panel-heading"><h2>{tr("相机设置")}</h2></div>
      <form onSubmit={save}>
        <div className="vio-panel-body startup-fields">
          {!connected && <p className="field-hint">{tr("连接设备后可以读取并修改相机设置。")}</p>}
          {connected && !saved && !error &&
            <p className="field-hint">{blocked ? tr("等待设备…") : tr("正在读取相机设置…")}</p>}
          {connected && saved && <>
            <label className="field">
              <span>{tr("最大曝光时间")} <small>µs</small></span>
              <input type="number" min={minimumExposure} max="50000" step="1" required
                value={exposure} disabled={disabled} onChange={(event) => setExposure(event.target.value)} />
              <small>{saved.source === "default" ? tr("设备默认") : tr("设备已保存")} {saved.exposure_max_us} µs
                {activeExposure ? tr(" · 当前采集 {0} µs", activeExposure) : ""}{tr("。")}
                {singleCamera ? tr("适用于预览、录制和 VIO。") : tr("适用于预览、录制、VIO 和 180/210 fps UVC。")}</small>
            </label>
            <div className="camera-orientation">
              <label><input type="checkbox" checked={leftInverted} disabled={disabled}
                onChange={(event) => setLeftInverted(event.target.checked)} /> {singleCamera ? tr("相机倒置") : tr("左目倒置")}</label>
              {!singleCamera && <label><input type="checkbox" checked={rightInverted} disabled={disabled}
                onChange={(event) => setRightInverted(event.target.checked)} /> {tr("右目倒置")}</label>}
            </div>
            <small className="field-hint">{tr("勾选后，对应相机在下次启动采集时将画面旋转 180°。请使用与画面方向匹配的 VIO 标定。")}</small>
          </>}
          {error && <p className="field-hint inline-error" role="alert">{localizeMessage(error)}</p>}
          {message && <p className="field-hint" role="status">{localizeMessage(message)}</p>}
        </div>
        {connected && saved && <div className="vio-panel-footer">
          <button type="submit" className="button primary" disabled={disabled || !changed || !validExposure}>
            {tr("保存相机设置")}
          </button>
        </div>}
      </form>
    </section>
  );
}

function App({ onSwitchLanguage }: { onSwitchLanguage: () => void }) {
  const i18n = useI18n();
  const { tr, localizeMessage, language } = i18n;
  const date = (text: string) => new Date(text).toLocaleString(language, { hour12: false });
  const [state, setState] = useState<Snapshot>(empty);
  const [online, setOnline] = useState(false);
  const connected = online && state.device.connected;
  const samplingImu = ["sampling", "stopping"].includes(state.allan?.status || "");
  const deviceReconnecting = online && state.device_reconnecting === true;
  const [tab, setTab] = useState<(typeof tabs)[number][0]>("calibration");
  const [connectOpen, setConnectOpen] = useState(false);
  const [hostKeyNotice, setHostKeyNotice] = useState<MessageKey | null>(null);
  const [boards, setBoards] = useState<Board[]>([]);
  const [board, setBoard] = useState("tidesense");
  const selectedBoard = boards.find((item) => item.id === board);
  const cameraCount = (state.device.connected ? state.device.camera_count : selectedBoard?.camera_count) ?? 2;
  const singleCamera = cameraCount === 1;
  const previewName = singleCamera ? tr("单目预览") : tr("双目预览");
  const imu = singleCamera ? "LSM6DSO" : "SC7U22";
  const [host, setHost] = useState("192.168.123.99");
  const [username, setUsername] = useState("root");
  const [password, setPassword] = useState("");
  const [vioPackage, setVioPackage] = useState<File | null>(null);
  const [vioUploadPercent, setVioUploadPercent] = useState(0);
  const [vioDraft, setVioDraft] = useState<VioOutputs | null>(null);
  const [mountInverted, setMountInverted] = useState<boolean | null>();
  const vioSaved = useRef<VioOutputs | null>(null);
  const mountKey = `tide:vio-mount:${state.device.fingerprint ?? state.device.host}`;
  const mountNotice = "安装角或坐标系已修改，保存配置或启动 VIO 后写入设备。";
  const [vioMessage, setVioMessage] = useState("");
  const [vioReadError, setVioReadError] = useState("");
  const vioRunning = ["running", "external"].includes(state.vio?.state || "");
  const vioOptions = vioRunning && state.vio?.vio_output
    ? { vio_output: state.vio.vio_output, output_frame: state.vio.output_frame,
        mount_rpy_deg: state.vio.mount_rpy_deg, mavlink: state.vio.mavlink, jpeg_quality: state.vio.jpeg_quality }
    : vioDraft;
  const rosOff = vioRunning && state.vio?.vio_output === "off";
  useEffect(() => {
    setMountInverted(undefined);
    if (!connected || singleCamera || deviceReconnecting || tab !== "vio") return;
    let active = true;
    // SchurVINS uses the first camera's calibrated optical frame for the mount.
    api("/camera/settings", undefined, "GET", AbortSignal.timeout(10000))
      .then((data: CameraSettings) => { if (active) setMountInverted(data.left_inverted); })
      .catch(() => { if (active) setMountInverted(null); });
    return () => { active = false; };
  }, [connected, singleCamera, deviceReconnecting, tab, mountKey]);
  useEffect(() => {
    setVioDraft(null);
    vioSaved.current = null;
    setVioMessage("");
    setVioReadError("");
    if (!connected || singleCamera || deviceReconnecting || tab !== "vio" || vioRunning) return;
    let active = true;
    api("/startup/settings", undefined, "GET", AbortSignal.timeout(10000))
      .then(({ vio_output, output_frame = "flu", mount_rpy_deg, mavlink, jpeg_quality }) => {
        if (!active) return;
        const saved = { vio_output, output_frame, mount_rpy_deg, mavlink, jpeg_quality };
        vioSaved.current = saved;
        const draft = restoreMount(mountKey, saved);
        setVioDraft(draft);
        if (draft !== saved) setVioMessage(mountNotice);
      })
      .catch((error) => { if (active) setVioReadError(error.message); });
    return () => { active = false; };
  }, [connected, singleCamera, deviceReconnecting, tab, vioRunning, state.device.host, mountKey]);
  const vioProgram = singleCamera ? "OpenVINS" : "SchurVINS";
  const vioPackageInput = useRef<HTMLInputElement>(null);
  const [busy, setBusy] = useState("");
  const [startupBusy, setStartupBusy] = useState(false);
  const [rebootedHost, setRebootedHost] = useState("");
  const [error, setError] = useState("");
  const [lens, setLens] = useState("fisheye");
  const [resolution, setResolution] = useState("");
  const [captureProfile, setCaptureProfile] = useState<{
    default_mode: [number, number];
    modes: [number, number][];
    camera_hz: number;
    imu_hz: number;
  }>();
  const [seconds, setSeconds] = useState(120);
  const [output, setOutput] = useState("");
  const [noise, setNoise] = useState("");
  const [noiseSource, setNoiseSource] = useState<string | { created: string; provisional?: boolean }>("");
  const noiseName = typeof noiseSource === "string" ? noiseSource :
    (noiseSource.provisional ? tr("LSM6DSO（含估算值） · ") : "LSM6DSO · ") + new Date(noiseSource.created).toLocaleString(language);
  const [captureId, setCaptureId] = useState("");
  const [targetSpec, setTargetSpec] = useState<TargetSpec>();
  const [boardWidth, setBoardWidth] = useState("");
  const [solveWidth, setSolveWidth] = useState("");
  const [boardNotice, setBoardNotice] = useState("");
  const [fullscreen, setFullscreen] = useState(false);
  const boardScale = useRef(0);
  const calibrationWorkspace = useRef<HTMLDivElement>(null);
  const [expanded, setExpanded] = useState(false);
  const [log, setLog] = useState("");
  const [logId, setLogId] = useState("");
  useEffect(() => {
    let alive = true,
      timer: ReturnType<typeof setTimeout>,
      socket: WebSocket;
    function connect() {
      socket = new WebSocket(
        `${location.protocol === "https:" ? "wss" : "ws"}://${location.host}/api/events`,
      );
      socket.onmessage = (event) => {
        if (typeof event.data === "string") {
          setState(JSON.parse(event.data) as Snapshot);
          setOnline(true);
        }
      };
      socket.onclose = () => {
        setOnline(false);
        if (alive) timer = setTimeout(connect, 1500);
      };
      socket.onerror = () => socket.close();
    }
    connect();
    return () => {
      alive = false;
      clearTimeout(timer);
      socket.close();
    };
  }, []);
  useEffect(() => {
    if (!logId) return;
    let alive = true;
    const refresh = () =>
      fetch(`/api/calibrations/${logId}/log`)
        .then((r) => r.json())
        .then((data) => {
          if (alive) setLog(data.text || "");
        })
        .catch(() => {});
    refresh();
    const timer = setInterval(refresh, 1500);
    return () => {
      alive = false;
      clearInterval(timer);
    };
  }, [logId]);
  useEffect(() => {
    let alive = true;
    setCaptureProfile(undefined);
    setResolution("");
    if (!connected) return;
    fetch("/api/camera/capture-profile")
      .then((response) => response.ok ? response.json() : null)
      .then((profile) => {
        if (!alive || !profile) return;
        setCaptureProfile(profile);
        setResolution(profile.default_mode.join("x"));
      })
      .catch(() => {});
    return () => { alive = false; };
  }, [connected, state.device.host, state.device.board]);
  useEffect(() => {
    if (state.device.connected && state.device.board && state.device.host) {
      setBoard(state.device.board);
      setHost(state.device.host);
    }
  }, [state.device.connected, state.device.board, state.device.host]);
  useEffect(() => {
    // IMU parameters and VIO packages belong to one board type.
    setNoise("");
    setNoiseSource("");
    setVioPackage(null);
    setCaptureId("");
  }, [cameraCount]);
  const imuRate = captureProfile ? `${captureProfile.imu_hz} Hz` : tr("设备设置");
  const previewResolution = state.frame ? `${state.frame.width}x${state.frame.height}` : "";
  useEffect(() => {
    if (!connected || deviceReconnecting || samplingImu || (tab !== "vio" && tab !== "results" && tab !== "allan")) return;
    const refresh = () => fetch("/api/vio/status").catch(() => {});
    refresh();
    const timer = setInterval(refresh, 3000);
    return () => clearInterval(timer);
  }, [connected, deviceReconnecting, tab, singleCamera, samplingImu]);
  useEffect(() => {
    if (!singleCamera && tab === "allan") setTab("calibration");
  }, [singleCamera, tab]);
  const recorder = state.recorder;
  const recording = recorder?.state === "recording";
  const recordingBusy =
    !!recorder &&
    ["preparing", "recording", "finalizing"].includes(recorder.state);
  const preview = !!recorder;
  const partialPreview = !singleCamera && preview && !!state.frame && (state.frame.camera_mask ?? 3) !== 3;
  const capturesForBoard = state.captures.filter((c) => (c.camera_count ?? c.report?.camera_count ?? 2) === cameraCount);
  const jobsForBoard = state.jobs.filter((job) => (job.camera_count ?? 2) === cameraCount);
  const candidates = capturesForBoard.filter((c) => c.status === "complete");
  const selected = candidates.find((c) => c.id === captureId) || candidates[0];
  const jobRunning = state.jobs.some((j) => j.status === "running");
  const transferRunning = Object.values(state.transfers).some((t) => t.status === "running");
  const transfer = selected ? state.transfers[selected.id] : undefined;
  const measured = Number(boardWidth) > 0 && Number(boardWidth) <= 10000;
  const solveMeasured = Number(solveWidth) > 0 && Number(solveWidth) <= 10000;
  useEffect(() => {
    fetch("/api/boards")
      .then((response) => {
        if (!response.ok) throw new Error("无法读取板型配置");
        return response.json() as Promise<Board[]>;
      })
      .then((available) => {
        setBoards(available);
        if (available.length && !available.some((item) => item.id === board)) {
          setBoard(available[0].id);
          setHost(available[0].default_host);
        }
      })
      .catch((reason) => setError(reason instanceof Error ? reason.message : String(reason)));
  }, []);
  useEffect(() => {
    fetch("/api/target")
      .then((response) => {
        if (!response.ok) throw new Error("无法生成标定板，请检查本地服务");
        return response.json();
      })
      .then(setTargetSpec)
      .catch((error) => setError(error instanceof Error ? error.message : String(error)));
  }, []);
  useEffect(() => {
    setSolveWidth(selected?.board_width_mm?.toString() || "");
  }, [selected?.id]);
  useEffect(() => {
    const changed = () => setFullscreen(!!document.fullscreenElement);
    document.addEventListener("fullscreenchange", changed);
    return () => document.removeEventListener("fullscreenchange", changed);
  }, []);
  function boardResized(pixels: number) {
    if (boardScale.current && Math.abs(boardScale.current - pixels) > 1) {
      setBoardWidth("");
      setBoardNotice("显示尺寸已变化，请重新测量。录制期间改变缩放或显示大小后，需要重新录制。");
    }
    boardScale.current = pixels;
  }
  async function action(name: string, callback: () => Promise<unknown>) {
    setBusy(name);
    setError("");
    try {
      await callback();
    } catch (e) {
      setError(e instanceof Error ? e.message : "操作失败");
    } finally {
      setBusy("");
    }
  }
  function changeHost(address: string) {
    setHost(address);
    setHostKeyNotice(null);
    setError("");
  }
  function forgetHostKey() {
    if (!window.confirm(tr("删除本机保存的 {0} 的 SSH 指纹？仅在确认设备已刷机或更换后继续。下次连接将信任新指纹。", host))) return;
    setHostKeyNotice(null);
    action("forget-host-key", async () => {
      const { removed } = await api("/device/forget-host-key", { host });
      setHostKeyNotice(removed ? "旧指纹已删除，请重新连接设备。" : "本机未保存此地址的 SSH 指纹。");
    });
  }
  function uploadVio(file: File): Promise<void> {
    return new Promise((resolve, reject) => {
      const request = new XMLHttpRequest();
      request.open("POST", "/api/vio/deploy");
      request.setRequestHeader("Content-Type", "application/octet-stream");
      request.upload.onprogress = (event) => {
        if (event.lengthComputable) setVioUploadPercent(Math.round(event.loaded / event.total * 100));
      };
      request.onload = () => {
        let result: { detail?: string } = {};
        try { result = JSON.parse(request.responseText); } catch { /* invalid response */ }
        if (request.status >= 200 && request.status < 300) resolve();
        else reject(new Error(result.detail || "VIO 部署失败"));
      };
      request.onerror = () => reject(new Error("上传中断，请检查本地服务"));
      request.send(file);
    });
  }
  async function startCalibration() {
    if (!selected) throw new Error("请先完成或导入一份录制");
    if (!noise.trim()) throw new Error("请先导入实测 IMU 噪声参数");
    if (!solveMeasured) throw new Error("请输入这段录制使用的标定板实测跨度");
    await api("/calibrations", {
      capture_id: selected.id,
      lens,
      noise,
      board_width_mm: Number(solveWidth),
    });
    if (document.fullscreenElement) await document.exitFullscreen();
    setTab("results");
  }
  const nano = state.device.nano;
  const noRecorder = connected && singleCamera && !nano?.preview_service;
  const noStorage = connected && singleCamera && state.device.free_bytes === null;
  const vioActive = ["running", "external"].includes(state.vio?.state || "");
  const imuWarning = nano && [
    !nano.accelerometer && tr("加速度计未识别"),
    !nano.gyroscope && tr("陀螺仪未识别"),
  ].filter(Boolean).join(" · ");
  const allanBlocked = !connected ? tr("请先连接 TideSense Nano。")
    : recordingBusy || transferRunning || state.vio_transfer?.status === "running" ? tr("请等待录制和数据传输完成。")
    : vioActive ? tr("请先停止 VIO 再进行 IMU 标定。")
    : imuWarning || "";
  const previewPanel = (
    <section className="panel preview-panel">
      <div className="panel-heading">
        <div>
          <p className="eyebrow">LIVE VIEW</p>
          <h2>{previewName}</h2>
        </div>
        <div className="heading-actions">
          <button
            className="icon-button"
            aria-label={tr("放大预览")}
            onClick={() => setExpanded(true)}
          >
            <Maximize2 size={17} />
          </button>
        </div>
      </div>
      <div className="camera-pair">
        <CameraView url={expanded ? undefined : state.preview_url} frame={state.frame} cameraCount={cameraCount} />
      </div>
      <div className="preview-status">
        <span className={`live-indicator ${preview ? "active" : ""}`} />
        {partialPreview ? tr("单目预览 · 双目恢复后可录制") : preview ? tr("实时预览") : tr("预览未启动")}
        <span className="preview-divider" />
        <span>{tr("相机输出方向")}</span>
        <span className="push-right">
          {recording ? (
            <>
              <span className="record-dot" /> REC {formatTime(recorder.elapsed)}
            </>
          ) : (
            tr("预览采样目标 5 Hz")
          )}
        </span>
      </div>
    </section>
  );
  return (
    <main className="shell">
      <header className="topbar">
        <div className="brand">
          <div className="brand-mark">
            <Waves size={31} strokeWidth={1.6} />
          </div>
          <div>
            <p className="eyebrow">TIDESENSE</p>
            <h1>TideConfigurator</h1>
            <p className="subtitle">{tr("视觉惯性设备配置与标定")}</p>
          </div>
        </div>
        <div className="topbar-right">
          <span className={`service-indicator ${online ? "online" : ""}`}>
            <i />
            {online ? tr("本地服务就绪") : tr("连接本地服务…")}
          </span>
          <button className="text-link" onClick={() => setTab("calibration")}>
            <Grid2X2 size={15} />
            {tr("标定板")}
          </button>
          <button type="button" className="text-link language-switch" title={tr("切换语言")}
            onClick={onSwitchLanguage}>
            <Languages size={16} aria-hidden="true" />
            {language === "en" ? <span lang="zh-CN">中文</span> : <span lang="en">English</span>}
          </button>
        </div>
      </header>
      <section className="device-card">
        <div className="device-main">
          <div className="device-icon">
            <Radio size={23} />
          </div>
          <div>
            <p className="eyebrow">
              {busy === "reboot" ? tr("正在重启设备") :
                deviceReconnecting ? tr("正在切换设备") : connected ? "CONNECTED DEVICE" : "DEVICE CONNECTION"}
            </p>
            <h2>{connected ? state.device.model : tr("连接你的 {0}", selectedBoard?.model || "TideSense")}</h2>
            <p className="mono muted">
              {connected
                ? [state.device.host, state.device.kernel, singleCamera ? state.device.architecture : null].filter(Boolean).join(" · ")
                : tr("通过局域网连接设备，开始预览与采集")}
            </p>
          </div>
        </div>
        <div className="device-meta">
          <div>
            <span>{tr("图像 / 同步")}</span>
            <strong>
              {preview && state.frame ? `${state.frame.width} × ${state.frame.height}` : "—"}
              <small title={nano ? tr("OV9281 · 内核驱动{0}", nano.sensor_bound ? tr("已绑定") : tr("未绑定")) : undefined}>
                {samplingImu ? tr("IMU 静置采样中") : preview ? tr("硬件同步 · 约 20 Hz") : tr("等待设备采集")}
              </small>
            </strong>
          </div>
          <div>
            <span>{singleCamera ? tr("SD 卡可用空间") : tr("连接时可用空间")}</span>
            <strong>
              {!connected ? "—" : noStorage ? tr("未挂载") : size(state.device.free_bytes ?? 0)}
              <small title={nano ? `LSM6DSO · ${imuWarning || tr("加速度计和陀螺仪已识别")}` : undefined}>
                {imuWarning || (samplingImu || preview ? `${imu} · ${imuRate}` : tr("图像与 IMU 同步采集"))}
              </small>
            </strong>
          </div>
        </div>
        <button
          className={
            connected
              ? "button secondary connect-button"
              : "button primary connect-button"
          }
          disabled={
            !online || deviceReconnecting || !!busy ||
            recordingBusy || transferRunning || samplingImu
          }
          onClick={() => {
            if (connected) return action("disconnect", () => api("/device/disconnect"));
            setHostKeyNotice(null);
            setError("");
            setConnectOpen(true);
          }}
        >
          {busy === "disconnect" ? (
            <LoaderCircle className="spin" size={16} />
          ) : (
            <Plug size={16} />
          )}
          {busy === "reboot" ? tr("设备重启中…") :
            deviceReconnecting ? tr("设备切换中…") : connected ? tr("断开连接") : tr("连接设备")}
        </button>
      </section>
      <nav className={singleCamera ? "tabs nano-tabs" : "tabs"} aria-label={tr("主要功能")}>
        {tabs.filter(([key]) => key !== "allan" || singleCamera).map(([key, label, Icon]) => (
          <button
            key={key}
            className={tab === key ? "active" : ""}
            onClick={() => setTab(key)}
            aria-current={tab === key ? "page" : undefined}
          >
            <Icon size={17} />
            {tr(label)}
            {key === "allan" && samplingImu && <span className="live-indicator active" aria-label={tr("采样中")} />}
            {key === "results" && jobsForBoard.length > 0 && (
              <span className="tab-count">{jobsForBoard.length}</span>
            )}
          </button>
        ))}
      </nav>
      {(error || state.error) && (
        <div className="error-banner" role="alert">
          <CircleHelp size={18} />
          <span>{localizeMessage(error || state.error)}</span>
          <button
            className="icon-button"
            aria-label={tr("关闭提示")}
            onClick={() => setError("")}
          >
            <X size={16} />
          </button>
        </div>
      )}
      {tab === "allan" && singleCamera ? (
        <AllanPanel state={state.allan} blocked={allanBlocked} pending={!!busy || deviceReconnecting}
          preview={preview} onStart={minutes => action("allan-start", () => api("/allan/start", { minutes }))}
          onStop={() => action("allan-stop", () => api("/allan/stop"))}
          onUse={(yaml, source) => {
            setNoise(yaml);
            setNoiseSource(source);
            setTab("calibration");
            requestAnimationFrame(() => document.querySelector(".solve-panel")?.scrollIntoView({ block: "center" }));
          }} />
      ) : tab === "calibration" || tab === "dataset" ? (
        <>
          <div className="page-heading">
            <div>
              <p className="eyebrow">
                {tab === "calibration"
                  ? "CALIBRATION WORKSPACE"
                  : "DATASET CAPTURE"}
              </p>
              <h2>
                {tab === "calibration"
                  ? tr(singleCamera ? "采集标定数据，校准单目与 IMU。" : "采集标定数据，校准双目与 IMU。")
                  : tr(singleCamera ? "录制单目图像与 IMU 数据。" : "录制双目图像与 IMU 数据。")}
              </h2>
              <p>
                {tab === "calibration"
                  ? tr("测量下方标定板的实际跨度，保持显示大小固定，移动设备录制。")
                  : tr("保存原始图像与 IMU，供回放、算法验证和离线处理使用。")}
              </p>
            </div>
            <span className="badge neutral">
              <Activity size={14} />
              {recorder ? localizeMessage(statusNames[recorder.state]) : tr("等待采集")}
            </span>
          </div>
          <div
            className={`workspace-grid ${tab === "calibration" ? "calibration-workspace" : ""}`}
            ref={calibrationWorkspace}
          >
            <div className="workspace-main">
              {tab === "calibration" ? (
                <section className="panel target-panel">
                  <div className="panel-heading compact">
                    <div>
                      <p className="eyebrow">CALIBRATION TARGET</p>
                      <h2>{tr("屏幕标定板")}</h2>
                    </div>
                    <button
                      className="button light"
                      disabled={recordingBusy}
                      onClick={() =>
                        action("fullscreen", async () => {
                          if (document.fullscreenElement)
                            await document.exitFullscreen();
                          else
                            await calibrationWorkspace.current?.requestFullscreen();
                        })
                      }
                    >
                      <Maximize2 size={15} />{" "}
                      {fullscreen ? tr("退出全屏") : tr("全屏显示")}
                    </button>
                  </div>
                  {targetSpec ? (
                    <TargetBoard
                      spec={targetSpec}
                      recording={recordingBusy}
                      onScale={boardResized}
                    />
                  ) : (
                    <p className="target-loading">{tr("正在生成标定板…")}</p>
                  )}
                </section>
              ) : (
                previewPanel
              )}
            </div>
            <aside className="workspace-side">
              {tab === "calibration" && (
                <section className="panel measurement-panel">
                  <div className="panel-heading compact">
                    <div>
                      <p className="eyebrow">TARGET SCALE</p>
                      <h3>{tr("测量标定板")}</h3>
                    </div>
                    <Grid2X2 size={19} className="muted" />
                  </div>
                  <p className="measurement-help">
                    {tr("用尺量左端黑色小方块的左外缘，到右端黑色小方块的右外缘。包含两端小方块，不包含白色留边。")}
                  </p>
                  <label className="field">
                    <span>
                      {tr("实测跨度")} <small>mm</small>
                    </span>
                    <input
                      type="number"
                      min="0.01"
                      max="10000"
                      step="any"
                      value={boardWidth}
                      disabled={recordingBusy}
                      placeholder={tr("输入尺上量出的距离")}
                      onChange={(e) => {
                        setBoardWidth(e.target.value);
                        setBoardNotice("");
                      }}
                    />
                  </label>
                  <p className="measurement-caption">
                    {targetSpec
                      ? tr("{0} × {1} 标签 · ", targetSpec.cols, targetSpec.rows)
                      : ""}
                    {tr("不限制显示或纸张尺寸。测量后保持浏览器缩放和标定板大小不变。")}
                  </p>
                  {boardNotice && (
                    <p className="inline-error" role="status">
                      {localizeMessage(boardNotice)}
                    </p>
                  )}
                </section>
              )}
              <section className="panel settings-panel">
                <div className="panel-heading">
                  <div>
                    <p className="eyebrow">CAPTURE SETUP</p>
                    <h2>{tab === "calibration" ? tr("标定设置") : tr("录制设置")}</h2>
                  </div>
                  <Settings2 size={19} className="muted" />
                </div>
                {tab === "calibration" && (
                  <>
                    <label className="field-label">{tr("镜头模式")}</label>
                    <div className="lens-options">
                      {[
                        ["wide", tr("广角"), "Radtan"],
                        ["fisheye", tr("鱼眼"), "Equidistant"],
                      ].map(([value, label, sub]) => (
                        <button
                          key={value}
                          className={`lens-option ${lens === value ? "chosen" : ""}`}
                          onClick={() => setLens(value)}
                          aria-pressed={lens === value}
                        >
                          <span className={`lens-symbol ${value}`} />
                          <strong>{label}</strong>
                          <small>{sub}</small>
                          <i className="radio-dot" />
                        </button>
                      ))}
                    </div>
                  </>
                )}
                <label className="field">
                  <span>{tr("采集尺寸")}</span>
                  <div className="select-wrap">
                    <select
                      value={previewResolution || resolution}
                      disabled={!captureProfile || preview || !!busy}
                      onChange={(e) => setResolution(e.target.value)}
                    >
                      {captureProfile?.modes.map(([width, height]) => (
                        <option key={`${width}x${height}`} value={`${width}x${height}`}>{width} × {height}</option>
                      )) ?? <option value={previewResolution}>{previewResolution.replace("x", " × ") || tr("设备默认")}</option>}
                    </select>
                    <ChevronDown size={15} />
                  </div>
                </label>
                <div className="readonly-pair">
                  <div>
                    <span>{tr("相机同步")}</span>
                    <strong>{captureProfile ? tr("硬件 · {0} Hz", captureProfile.camera_hz) : tr("设备设置")}</strong>
                  </div>
                  <div>
                    <span>{tr("IMU 采样")}</span>
                    <strong>{imuRate}</strong>
                  </div>
                </div>
                <label className="field">
                  <span>
                    {tr("录制时长")} <small>{tr("秒，0 表示手动停止")}</small>
                  </span>
                  <input
                    type="number"
                    min="0"
                    max="86400"
                    value={seconds}
                    disabled={recordingBusy}
                    onChange={(e) => setSeconds(Number(e.target.value))}
                  />
                </label>
                {tab === "dataset" && !singleCamera && (
                  <label className="field">
                    <span>
                      {tr("设备录制目录")} <small>{tr("可选")}</small>
                    </span>
                    <input
                      value={output}
                      disabled={recordingBusy}
                      onChange={(e) => setOutput(e.target.value)}
                      placeholder={tr("留空自动生成新目录")}
                    />
                    <small>{tr("已有目录不会被覆盖或删除。")}</small>
                  </label>
                )}
                <div className="capture-actions">
                  {(error || state.error) && (
                    <p className="capture-error" role="alert">
                      {localizeMessage(error || state.error)}
                    </p>
                  )}
                  {!preview ? (
                    <button
                      className="button secondary full"
                      disabled={!connected || !!busy || noRecorder || vioActive || transferRunning || samplingImu}
                      onClick={() =>
                        action("preview", () => {
                          const [width, height] = resolution.split("x").map(Number);
                          return api("/preview", resolution ? { width, height } : {});
                        })
                      }
                    >
                      {busy === "preview" ? (
                        <LoaderCircle className="spin" size={17} />
                      ) : (
                        <Play size={17} />
                      )}
                      {busy === "preview" ? tr("启动采集…") : tr("启动预览")}
                    </button>
                  ) : recordingBusy ? (
                    <button
                      className="button danger full"
                      disabled={recorder.state !== "recording" || !!busy}
                      onClick={() =>
                        action("stop", () => api("/recordings/stop"))
                      }
                    >
                      {recorder.state === "finalizing" ||
                      recorder.state === "preparing" ? (
                        <LoaderCircle className="spin" size={16} />
                      ) : (
                        <Square size={15} />
                      )}
                      {recorder.state === "recording"
                        ? tr("停止录制 · {0}", formatTime(recorder.elapsed))
                        : localizeMessage(statusNames[recorder.state])}
                    </button>
                  ) : (
                    <button
                      className="button primary full"
                      disabled={
                        !connected || !!busy || partialPreview || noStorage ||
                        (tab === "calibration" && (!measured || !targetSpec)) ||
                        transferRunning
                      }
                      onClick={() =>
                        action("record", () =>
                          api("/recordings", {
                            kind: tab,
                            output: singleCamera ? "" : output,
                            seconds,
                            ...(tab === "calibration"
                              ? { board_width_mm: Number(boardWidth) }
                              : {}),
                          }),
                        )
                      }
                    >
                      {busy === "record" ? (
                        <LoaderCircle className="spin" size={17} />
                      ) : (
                        <span className="button-record-dot" />
                      )}
                      {tr("开始录制")}
                    </button>
                  )}
                  <p className="field-hint">
                    {samplingImu ? tr("正在静置采样，请在「IMU 标定」中结束采样后再启动预览。")
                      : noRecorder ? tr("设备未安装单目预览服务。")
                      : noStorage ? tr("SD 卡未挂载，请挂载后重新连接设备。")
                      : !preview && vioActive ? tr("请先停止 VIO 再启动预览。")
                      : recordingBusy
                      ? tr("{0} {1}图像已提交 · 停止后等待写盘完成", recorder.pairs, tr(singleCamera ? "帧" : "对"))
                      : singleCamera ? tr("录制时预览约 2 帧/秒，图像和 IMU 保存到 Nano 的 SD 卡。")
                      : tab === "calibration"
                        ? tr("每次标定录制都会保存到独立目录。")
                        : tr("保存原始图像和 IMU，无损压缩，不运行 VIO。")}
                  </p>
                </div>
              </section>
              {tab === "calibration" && previewPanel}
              {tab === "calibration" && capturesForBoard.filter((c) => (c.kind === "imported" || c.kind === "recovered") && state.transfers[c.id]?.status !== "complete" && state.transfers[c.id]).map((c) => <TransferStatus key={c.id} value={state.transfers[c.id]} />)}
              {tab === "calibration" && (
                <section className="panel solve-panel">
                  <div className="panel-heading compact">
                    <div>
                      <p className="eyebrow">CALIBRATION</p>
                      <h3>{tr("准备求解")}</h3>
                    </div>
                    <Activity size={19} className="muted" />
                  </div>
                  <label className="field">
                    <span>{tr("录制数据")}</span>
                    <div className="select-wrap">
                      <select
                        value={selected?.id || ""}
                        onChange={(e) => setCaptureId(e.target.value)}
                        disabled={!candidates.length}
                      >
                        <option value="" disabled>
                          {tr("完成录制或导入数据")}
                        </option>
                        {candidates.map((c) => (
                          <option value={c.id} key={c.id}>
                            {date(c.created)} · {c.pairs} {singleCamera ? tr("帧") : tr("对")}
                          </option>
                        ))}
                      </select>
                      <ChevronDown size={15} />
                    </div>
                  </label>
                  <label className="field">
                    <span>
                      {tr("录制时标定板跨度")} <small>mm</small>
                    </span>
                    <input
                      type="number"
                      min="0.01"
                      max="10000"
                      step="any"
                      value={solveWidth}
                      onChange={(e) => setSolveWidth(e.target.value)}
                      placeholder={tr("这段数据录制时的实测跨度")}
                    />
                    <small>
                      {tr("使用本页 6 × 4 图案。尺寸取自该段录制，不随当前屏幕显示大小更新。")}
                    </small>
                  </label>
                  <label className="file-upload">
                    <input
                      key={cameraCount}
                      type="file"
                      accept=".yaml,.yml"
                      onChange={async (e) => {
                        const file = e.target.files?.[0];
                        if (file) {
                          setNoise(await file.text());
                          setNoiseSource(file.name);
                        }
                      }}
                    />
                    <Upload size={17} />
                    <span>
                      <strong>{noiseName || tr("导入 IMU 噪声参数")}</strong>
                      <small>
                        {noiseName
                          ? tr("参数已载入，可展开检查")
                          : tr("选择实测噪声 YAML 文件")}
                      </small>
                    </span>
                    <span className="file-extension">YAML</span>
                  </label>
                  {noise && (
                    <details className="noise-details">
                      <summary>{tr("查看噪声参数")}</summary>
                      <textarea
                        aria-label={tr("IMU 噪声参数")}
                        value={noise}
                        onChange={(e) => setNoise(e.target.value)}
                        rows={6}
                      />
                    </details>
                  )}
                  <div className="model-row">
                    <span>{tr("IMU 模型")}</span>
                    <code>scale-misalignment</code>
                  </div>
                  {selected && !selected.local ? (
                    <>
                      <button
                        className="button light full"
                        disabled={!!busy || transfer?.status === "running"}
                        onClick={() =>
                          action("retrieve", () =>
                            api(`/captures/${selected.id}/retrieve`),
                          )
                        }
                      >
                        {transfer?.status === "running" ? (
                          <LoaderCircle className="spin" size={16} />
                        ) : (
                          <ArrowDownToLine size={16} />
                        )}
                        {transfer?.status === "running"
                          ? tr("正在准备数据…")
                          : tr("将录制取回电脑")}
                      </button>
                      {transfer?.status === "failed" && <>
                        <p className="inline-error">{localizeMessage(transfer.error)}</p>
                        {!singleCamera && transfer.stage === "prepare" && <button className="button light full" disabled={!!busy} onClick={() => action("recover", async () => {
                          const copy = await api(`/captures/${selected.id}/recover`); setCaptureId(copy.id);
                        })}>{tr("剔除坏帧后另存并准备标定")}</button>}
                      </>}
                    </>
                  ) : (
                    <button
                      className="button primary full"
                      disabled={
                        !selected?.local ||
                        !noise.trim() ||
                        !solveMeasured ||
                        !!busy ||
                        jobRunning
                      }
                      onClick={() => action("calibrate", startCalibration)}
                    >
                      {jobRunning ? (
                        <LoaderCircle className="spin" size={17} />
                      ) : (
                        <ArrowRight size={17} />
                      )}
                      {jobRunning ? tr("标定任务运行中") : tr("开始标定")}
                    </button>
                  )}
                  {!!selected?.report?.dropped_camera_pairs && <p className="field-hint">{tr("已剔除")} {selected.report.dropped_camera_pairs} {tr("对损坏图像，保留原时间戳和完整 IMU。")}</p>}
                  {!!selected?.report?.dropped_camera_frames && <p className="field-hint">{tr("录制跳过")} {selected.report.dropped_camera_frames} {tr("帧，保留实际图像时间戳。")}</p>}
                  {transfer && <TransferStatus value={transfer} />}
                  {selected?.prepared && !transfer && <p className="field-hint">{tr("已准备好校验、哈希与 bag，标定时直接复用。")}</p>}
                  <p className="field-hint">
                    {tr("同一份录制依次求解相机与相机–IMU 参数。")}
                    {singleCamera && <>{tr("可在")}<button className="text-link inline-link" type="button"
                      onClick={() => setTab("allan")}>{tr("IMU 标定")}</button>{tr("中静置采样，或在模板中填写实测采样率和噪声参数。")}</>}
                    <a
                      className="inline-link"
                      href="/api/noise-template.yaml"
                      download
                    >
                      {tr("下载噪声参数模板")}
                    </a>
                  </p>
                </section>
              )}
            </aside>
          </div>
          {tab === "dataset" && (
            <section className="panel history-panel">
              <div className="panel-heading compact">
                <h3>{tr("录制记录")}</h3>
                <span className="muted">{capturesForBoard.length} {tr("份")}</span>
              </div>
              {capturesForBoard.length ? (
                capturesForBoard.map((c) => (
                  <div className="capture-entry" key={c.id} data-capture-id={c.id}><div className="capture-row">
                    <FolderOpen size={17} />
                    <div>
                      <strong>{c.local || c.remote}</strong>
                      <small>
                        {date(c.created)} · {c.pairs} {singleCamera ? tr("帧") : tr("对")} ·{" "}
                        {formatTime(c.elapsed)}
                      </small>
                    </div>
                    <span
                      className={`badge ${c.status === "complete" ? "good" : "neutral"}`}
                    >
                      {localizeMessage(statusNames[c.status]) || c.status}
                    </span>
                  </div>{state.transfers[c.id] && <TransferStatus value={state.transfers[c.id]} />}
                    <div className="capture-entry-actions">
                      {c.status === "complete" && !c.local && (
                        <button className="button light" disabled={!!busy || state.transfers[c.id]?.status === "running"}
                          onClick={() => action(`retrieve-${c.id}`, () => api(`/captures/${c.id}/retrieve`))}>
                          {state.transfers[c.id]?.status === "running" ? tr("正在准备…") : tr("取回电脑")}
                        </button>
                      )}
                      {c.status === "complete" && <button className="button light" disabled={!!busy} onClick={() => {
                        setCaptureId(c.id);
                        setTab("calibration");
                        setTimeout(() => document.querySelector(".solve-panel")?.scrollIntoView({ behavior: "smooth", block: "start" }), 0);
                      }}>{tr("标定")}</button>}
                      {!singleCamera && state.transfers[c.id]?.status === "failed" && state.transfers[c.id]?.stage === "prepare" &&
                        <button className="button light" disabled={!!busy} onClick={() => action(`recover-${c.id}`, async () => {
                          const copy = await api(`/captures/${c.id}/recover`); setCaptureId(copy.id);
                        })}>{tr("剔除坏帧后另存副本")}</button>}
                      <button className="button danger" disabled={!!busy || recordingBusy || jobRunning || transferRunning}
                        onClick={() => {
                          if (!window.confirm(tr("删除这条记录及 TideConfigurator 管理的录制文件？导入的外部原始目录不会删除。此操作无法撤销。"))) return;
                          action(`delete-${c.id}`, async () => {
                            await api(`/captures/${c.id}`, undefined, "DELETE");
                            if (captureId === c.id) setCaptureId("");
                          });
                        }}>{tr("删除")}</button>
                    </div>
                    {!!c.report?.dropped_camera_frames && <p className="field-hint">{tr("录制跳过")} {c.report.dropped_camera_frames} {tr("帧，保留实际图像时间戳。")}</p>}
                    {!!c.report?.dropped_camera_pairs && <p className="field-hint">{tr("已剔除")} {c.report.dropped_camera_pairs} {tr("对坏帧，保留原时间戳和完整 IMU。")}</p>}
                  </div>
                ))
              ) : (
                <div className="empty-history">
                  <FolderOpen size={26} />
                  <p>{tr("还没有录制数据")}</p>
                  <span>{tr("连接设备后，开始一份新的数据集录制。")}</span>
                </div>
              )}
            </section>
          )}
        </>
      ) : tab === "startup" ? (
        <div className="startup-panels" key={connected ? `${state.device.board}/${state.device.host}` : "disconnected"}>
          {!singleCamera && (
            <StartupPanel connected={connected}
              blocked={deviceReconnecting || busy === "reboot" || state.light_meter?.state === "running"} onBusy={setStartupBusy}>
              <LightMeter connected={connected} host={state.device.host}
                disabled={startupBusy || Boolean(state.recorder) || Boolean(busy) ||
                  Boolean(state.vio && !["stopped", "disconnected"].includes(state.vio.state))} />
            </StartupPanel>
          )}
          <CameraSettingsPanel connected={connected} blocked={deviceReconnecting || busy === "reboot" || startupBusy}
            activeExposure={recorder?.exposure_max_us} singleCamera={singleCamera} />
          <section className="panel startup-panel">
            <div className="panel-heading"><h2>{tr("设备")}</h2></div>
            <div className="vio-panel-footer">
              <button type="button" className="button secondary"
                disabled={!connected || deviceReconnecting || !!busy || startupBusy || samplingImu || recordingBusy ||
                  transferRunning || state.light_meter?.state === "running" || state.vio_transfer?.status === "running"}
                onClick={() => {
                  if (!window.confirm(singleCamera
                    ? tr("重启设备？当前预览和 VIO 会中断。")
                    : tr("重启设备？当前预览、UVC 和 VIO 会中断。"))) return;
                  setRebootedHost("");
                  action("reboot", async () => {
                    await api("/device/reboot");
                    setRebootedHost(state.device.host ?? "");
                  });
                }}>
                {busy === "reboot" ? <LoaderCircle className="spin" size={15} /> : <RefreshCw size={15} />}
                {busy === "reboot" ? tr("等待设备重新连接…") : tr("重启设备")}
              </button>
              {connected && rebootedHost && rebootedHost === state.device.host &&
                <p className="field-hint" role="status">{tr("设备已重启并重新连接。")}</p>}
            </div>
          </section>
        </div>
      ) : tab === "vio" ? (
        <>
          <div className="page-heading">
            <div>
              <p className="eyebrow">VIO RUNTIME</p>
              <h2>{tr("部署并运行")} {vioProgram}</h2>
              <p>{tr("查看 ROS 2 实时轨迹与设备 CPU 占用率。")}</p>
            </div>
          </div>
          {rosOff ? <section className="panel vio-trajectory-panel panel-heading">
            <h3>{tr("ROS 2 已关闭，实时轨迹和图像不可用")}</h3>
            <span className="badge neutral">{tr("设备 CPU")} {state.cpu_percent == null ? "—" : `${state.cpu_percent.toFixed(1)}%`}</span>
          </section> : <React.Suspense fallback={<section className="panel vio-trajectory-panel vio-trajectory-loading">{tr("正在载入轨迹视图…")}</section>}>
            <VioTrajectory cpuPercent={state.cpu_percent} rosError={state.ros?.error}
              showImages={connected && !singleCamera && !!state.ros?.connected &&
                vioRunning && state.vio?.vio_output !== "pose"} />
          </React.Suspense>}
          <div className="vio-grid">
            <form className="panel vio-panel" onSubmit={(event) => {
              event.preventDefault();
              if (!singleCamera && !vioDraft) return;
              const saveOnly = ((event.nativeEvent as SubmitEvent).submitter as HTMLButtonElement)?.value === "save";
              setVioMessage("");
              action(saveOnly ? "vio-save" : "vio-start", async () => {
                await api(saveOnly ? "/vio/settings" : "/vio/start", vioDraft ? {
                  ros: vioDraft.vio_output !== "off", images: vioDraft.vio_output === "pose_images",
                  jpeg_quality: vioDraft.jpeg_quality ?? VIO_IMAGE_QUALITY, mavlink: vioDraft.mavlink,
                  output_frame: vioDraft.output_frame,
                  mount_rpy_deg: vioDraft.mount_rpy_deg,
                } : undefined);
                if (vioDraft) {
                  rememberMount(mountKey, vioDraft);
                  vioSaved.current = vioDraft;
                }
                setVioMessage(saveOnly ? "已保存到设备，手动和开机启动均使用此配置。" : "");
              });
            }}>
              <div className="panel-heading">
                <div><p className="eyebrow">RUN STATUS</p><h3>{tr("运行状态")}</h3></div>
                <span className={`badge ${state.vio?.state === "running" || state.vio?.state === "external" ? "good" : "neutral"}`}>
                  {state.vio?.state === "running" ? tr("运行中 · PID {0}", state.vio.pid) :
                   state.vio?.state === "external" ? tr("外部启动 · PID {0}", state.vio.pid) :
                   state.vio?.state === "stopped" ? tr("已停止") : connected ? tr("状态未知") : tr("未连接")}
                </span>
              </div>
              <div className="vio-panel-body">
                <div className="vio-paths">
                  <div><span>{tr("启动程序")}</span><code>{state.vio?.path || tr("连接设备后显示")}</code></div>
                  <div><span>{singleCamera ? tr("估计器配置") : tr("标定配置")}</span><code>{state.vio?.config || tr("连接设备后显示")}</code></div>
                  <div><span>{singleCamera ? tr("估计器配置 SHA-256") : tr("设备配置 SHA-256")}</span><code className="hash-value">{state.vio?.config_sha256 || (connected ? tr("无法读取") : tr("连接设备后显示"))}</code></div>
                  <div><span>{tr("运行日志")}</span><code>{state.vio?.log || tr("连接设备后显示")}</code></div>
                </div>
                <p className="field-hint">{tr("启动前会关闭相机预览；录制和数据取回完成后才能启动 VIO。")}</p>
                {singleCamera ? <p className="field-hint">{tr("OpenVINS 发布位姿和跟踪状态。上方校验值仅对应估计器配置，不含相机和 IMU 标定文件。")}</p>
                  : vioOptions ? <>
                      <p className="field-hint">{tr("手动和开机启动共用以下配置。点击「启动 VIO」也会自动保存。")}</p>
                      <VioOutputFields value={vioOptions} inverted={mountInverted} onChange={(value) => {
                        setVioDraft(value);
                        const pending = vioSaved.current && rememberMount(mountKey, vioSaved.current, value);
                        setVioMessage(pending ? mountNotice : "");
                      }}
                        disabled={!connected || !!busy || state.vio?.state !== "stopped"} />
                    </> : connected && !vioRunning && !vioReadError && <p className="field-hint">{tr("正在读取 VIO 配置…")}</p>}
                {vioReadError && <p className="field-hint inline-error" role="alert">{localizeMessage(vioReadError)}</p>}
                {vioMessage && <p className="field-hint" role="status">{localizeMessage(vioMessage)}</p>}
                {state.vio?.state === "stopped" && state.vio.last_error &&
                  <p className="field-hint inline-error">{tr("上次退出：")}{localizeMessage(state.vio.last_error)}</p>}
              </div>
              <div className="vio-panel-footer">
                <button type="submit" className="button primary"
                  disabled={!connected || !!busy || (!singleCamera && !vioDraft) || samplingImu || recordingBusy || transferRunning || state.vio?.state !== "stopped"}>
                  {busy === "vio-start" ? <LoaderCircle className="spin" size={16} /> : <Play size={16} />}
                  {tr("启动 VIO")}
                </button>
                {!singleCamera && <button type="submit" value="save" className="button light"
                  disabled={!connected || !!busy || !vioDraft || state.vio?.state !== "stopped"}>{tr("保存 VIO 配置")}</button>}
                <button type="button" className="button light" disabled={!connected || !!busy || !vioRunning}
                  onClick={() => action("vio-stop", () => api("/vio/stop"))}>
                  {busy === "vio-stop" ? <LoaderCircle className="spin" size={16} /> : <Square size={15} />}
                  {tr("停止 VIO")}
                </button>
              </div>
            </form>
            <section className="panel vio-panel">
              <div className="panel-heading">
                <div><p className="eyebrow">INSTALL PACKAGE</p><h3>{tr("上传部署")}</h3></div>
              </div>
              <div className="vio-panel-body">
                <p className="vio-description">{singleCamera
                  ? tr("选择包含 Nano 相机和 IMU 标定的 ARMv7 OpenVINS 发布包。安装会校验文件并备份旧版本。")
                  : tr("选择当前板型的 SchurVINS 发布包。安装前会校验文件，保留设备上的标定配置，并备份旧程序。")}</p>
                <label className={`file-upload vio-file-upload ${!connected || !!busy ? "disabled" : ""}`}>
                  <input key={cameraCount} ref={vioPackageInput} type="file" accept=".tar,.tar.gz,.tgz" disabled={!connected || !!busy}
                    onChange={(event) => setVioPackage(event.target.files?.[0] || null)} />
                  <Upload size={19} />
                  <span>
                    <strong>{vioPackage?.name || tr("选择本地发布包")}</strong>
                    <small>{vioPackage ? size(vioPackage.size) : tr("支持 .tar 和 .tar.gz")}</small>
                  </span>
                  <span className="file-extension">VIO</span>
                </label>
                {busy === "vio-deploy" && state.vio_transfer?.status !== "running" &&
                  <p className="field-hint">{tr("上传到本地服务")} {vioUploadPercent}%</p>}
                {state.vio_transfer?.status === "running" && <div className="vio-progress">
                  <span>{state.vio_transfer.stage === "browser_upload" ? tr("接收本地文件") :
                         state.vio_transfer.stage === "verify" ? tr("检查发布包") :
                         state.vio_transfer.stage === "device_upload" ? tr("上传到设备") : tr("在设备上安装")}</span>
                  {state.vio_transfer.total > 0 &&
                    <progress max={state.vio_transfer.total} value={state.vio_transfer.bytes} />}
                </div>}
                {state.vio_transfer?.status === "complete" &&
                  <p className="field-hint success">{tr("部署完成。")}{state.vio_transfer.backup && tr("旧版本备份：{0}", state.vio_transfer.backup)}</p>}
                {state.vio_transfer?.status === "failed" &&
                  <p className="field-hint inline-error">{localizeMessage(state.vio_transfer.error)}</p>}
              </div>
              <div className="vio-panel-footer">
                <button className="button secondary" disabled={!connected || !vioPackage || !!busy || samplingImu || recordingBusy || transferRunning || state.vio?.state !== "stopped"}
                  onClick={() => action("vio-deploy", async () => {
                    if (!vioPackage) return;
                    setVioUploadPercent(0);
                    await uploadVio(vioPackage);
                    setVioPackage(null);
                    if (vioPackageInput.current) vioPackageInput.current.value = "";
                  })}>
                  {busy === "vio-deploy" ? <LoaderCircle className="spin" size={16} /> : <Upload size={16} />}
                  {busy === "vio-deploy" ? tr("部署中…") : tr("上传并部署")}
                </button>
              </div>
            </section>
          </div>
        </>
      ) : (
        <>
          <div className="page-heading">
            <div>
              <p className="eyebrow">CALIBRATION HISTORY</p>
              <h2>{tr("标定任务与结果")}</h2>
              <p>{tr("查看任务状态、求解日志和结果报告，下载或应用 VIO 配置。")}</p>
            </div>
            <button
              className="button light"
              onClick={() => setTab("calibration")}
            >
              <Target size={16} />
              {tr("新建标定")}
            </button>
          </div>
          {!jobsForBoard.length ? (
            <section className="panel empty-results">
              <div className="empty-result-icon">
                <FileText size={32} strokeWidth={1.3} />
              </div>
              <h3>{tr("还没有标定任务")}</h3>
              <p>{tr("完成录制后，在“数据录制”的记录中点击“标定”。")}</p>
              <button
                className="button primary"
                onClick={() => setTab("calibration")}
              >
                {tr("进入相机标定")}
                <ArrowRight size={16} />
              </button>
            </section>
          ) : (
            jobsForBoard.map((job) => (
              <section className="panel job-panel" key={job.id}>
                <div className="panel-heading">
                  <div>
                    <p className="eyebrow">
                      {date(job.created)} ·{" "}
                      {job.lens === "wide" ? tr("广角") : tr("鱼眼")}
                      {job.board_width_mm
                        ? tr(" · 标定板跨度 {0} mm", job.board_width_mm)
                        : ""}
                    </p>
                    <h3>
                      {job.status === "running"
                        ? localizeMessage(stageNames[job.stage]) || tr("正在标定")
                        : job.status === "complete"
                          ? tr("标定求解完成")
                          : tr("标定{0}", localizeMessage(statusNames[job.status]) || job.status)}
                    </h3>
                  </div>
                  <span
                    className={`badge ${job.status === "complete" ? "good" : job.status === "failed" ? "bad" : "neutral"}`}
                  >
                    {job.status === "running" && (
                      <LoaderCircle className="spin" size={13} />
                    )}
                    {localizeMessage(statusNames[job.status])}
                  </span>
                </div>
                {job.status === "running" && (
                  <div className="job-progress">
                    {["export", "cameras", "imucam", "summary"].map((s, i) => (
                      <div
                        key={s}
                        className={
                          ["export", "cameras", "imucam", "summary"].indexOf(
                            job.stage,
                          ) >= i
                            ? "done"
                            : ""
                        }
                      >
                        <span />
                        {localizeMessage(stageNames[s])}
                      </div>
                    ))}
                  </div>
                )}
                {job.status === "running" && job.stage === "export" && job.result?.progress && <p className="field-hint">{job.result.progress.cached ? tr("复用已校验的 bag 与输入哈希") : transferLabel(i18n, { ...job.result.progress, status: "running" })}</p>}
                {job.result?.preparation_reused && <p className="field-hint">{tr("本次复用了已校验的 bag 与输入哈希。")}</p>}
                {job.status === "complete" && job.result && (
                  <>
                    <div className="result-metrics">
                      {job.camera_count !== 1 && <div>
                        <span>{tr("实测双目基线")}</span>
                        <strong>
                          {(job.result.baseline_m * 1000).toFixed(3)}
                          <small>mm</small>
                        </strong>
                      </div>}
                      <div>
                        <span>{job.camera_count === 1 ? tr("相机") : tr("左相机")}{tr("时间偏移")}</span>
                        <strong>
                          {(job.result.camera_imu_shifts_s[0] * 1000).toFixed(
                            3,
                          )}
                          <small>ms</small>
                        </strong>
                      </div>
                      <div>
                        <span>{tr("质量状态")}</span>
                        <strong className="review-label">{tr("待复核")}</strong>
                      </div>
                    </div>
                    <p className="panel-note">
                      <CircleHelp size={14} />
                      {tr("求解完成不等于精度合格，请检查 PDF 报告及独立 VIO 运行结果。")}
                    </p>
                  </>
                )}
                {job.status === "complete" && job.config_sha256 && (
                  <div className="calibration-config-hash">
                    <div className="calibration-config-hash-heading">
                      <span>{tr("本次标定 VIO 配置 SHA-256")}</span>
                      {connected && state.vio?.config_sha256 === job.config_sha256 &&
                        <span className="badge good">{tr("当前使用")}</span>}
                    </div>
                    <code className="hash-value">{job.config_sha256}</code>
                  </div>
                )}
                {job.error && <pre className="job-error">{localizeMessage(job.error)}</pre>}
                <div className="job-actions">
                  <button
                    className="button light"
                    onClick={() => setLogId(job.id)}
                  >
                    <FileText size={15} />
                    {tr("查看日志")}
                  </button>
                  {job.status !== "running" && (
                    <button className="button danger-outline" disabled={!!busy}
                      onClick={() => {
                        if (!window.confirm(tr("删除这条标定记录、结果和报告？原始录制数据不会删除。此操作无法撤销。"))) return;
                        action(`delete-job-${job.id}`, async () => {
                          await api(`/calibrations/${job.id}`, undefined, "DELETE");
                          if (logId === job.id) { setLogId(""); setLog(""); }
                        });
                      }}>{tr("删除")}</button>
                  )}
                  {job.status === "running" && (
                    <button
                      className="button danger-outline"
                      onClick={() =>
                        action("cancel", () =>
                          api(`/calibrations/${job.id}/cancel`),
                        )
                      }
                    >
                      {tr("取消任务")}
                    </button>
                  )}
                  {job.status === "complete" && (
                    <>
                      <a
                        className="button light"
                        href={`/api/calibrations/${job.id}/files/dataset-report-cam.pdf`}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {job.camera_count === 1 ? tr("单目报告") : tr("双目报告")}
                        <ExternalLink size={14} />
                      </a>
                      <a
                        className="button light"
                        href={`/api/calibrations/${job.id}/files/dataset-report-imucam.pdf`}
                        target="_blank"
                        rel="noreferrer"
                      >
                        {tr("相机–IMU 报告")}
                        <ExternalLink size={14} />
                      </a>
                      <div className="job-vio-actions push-right">
                        <a
                          className="button primary"
                          href={`/api/calibrations/${job.id}/files/${job.camera_count === 1 ? "openvins-calibration.zip" : "schurvins.yaml"}`}
                          download
                        >
                          <Download size={15} />
                          {tr("下载 VIO 配置")}
                        </a>
                        <button
                          className="button secondary"
                          disabled={!connected || !!busy || samplingImu || state.vio?.state !== "stopped" || (job.camera_count ?? 2) !== cameraCount}
                          title={state.vio?.state !== "stopped" ? tr("请先停止 VIO") : undefined}
                          onClick={() => action(`apply-${job.id}`, async () => {
                            await api(`/calibrations/${job.id}/apply`);
                          })}
                        >
                          {busy === `apply-${job.id}` ? <LoaderCircle className="spin" size={15} /> : <Upload size={15} />}
                          {busy === `apply-${job.id}` ? tr("应用中…") : tr("应用到设备")}
                        </button>
                      </div>
                    </>
                  )}
                </div>
              </section>
            ))
          )}
        </>
      )}
      <footer>
        <span>
          <Waves size={16} /> TideSense
        </span>
        <span>{tr("本地运行 · 原始数据留在你的设备与电脑")}</span>
        <span className="footer-end">TideConfigurator</span>
      </footer>
      {connectOpen && (
        <div
          className="modal-backdrop"
          onClick={() => !busy && setConnectOpen(false)}
        >
          <section
            className="modal"
            role="dialog"
            aria-modal="true"
            aria-labelledby="connect-title"
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-heading">
              <div>
                <p className="eyebrow">DEVICE CONNECTION</p>
                <h2 id="connect-title">{tr("连接设备")}</h2>
              </div>
              <button
                className="icon-button"
                aria-label={tr("关闭连接窗口")}
                disabled={!!busy}
                onClick={() => setConnectOpen(false)}
              >
                <X size={20} />
              </button>
            </div>
            <p className="muted modal-description">
              {tr("电脑和设备需在同一网络，使用 SSH 建立连接。")}
            </p>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                setHostKeyNotice(null);
                action("connect", async () => {
                  await api("/device/connect", { board, host, username, password });
                  setPassword("");
                  setConnectOpen(false);
                });
              }}
            >
              <label className="field">
                <span>{tr("板型")}</span>
                <select value={board} disabled={!!busy} onChange={(event) => {
                  const selected = boards.find((item) => item.id === event.target.value);
                  setBoard(event.target.value);
                  if (selected) changeHost(selected.default_host);
                }}>
                  {boards.map((item) => <option key={item.id} value={item.id}>{item.model}</option>)}
                </select>
              </label>
              <div className="field">
                <div className="host-field-heading">
                  <label className="field-label" htmlFor="device-host">{tr("设备地址")}</label>
                  <button type="button" className="text-link" onClick={forgetHostKey}
                    disabled={!!busy || connected || !host.trim()}>
                    <KeyRound size={14} />
                    {tr("删除旧指纹")}
                  </button>
                </div>
                <input
                  id="device-host"
                  autoFocus
                  value={host}
                  disabled={!!busy}
                  onChange={(e) => changeHost(e.target.value)}
                  placeholder="192.168.123.99"
                  required
                  autoComplete="off"
                />
                {hostKeyNotice && <small role="status">{tr(hostKeyNotice)}</small>}
              </div>
              <label className="field">
                <span>{tr("用户名")}</span>
                <input
                  value={username}
                  onChange={(e) => setUsername(e.target.value)}
                  required
                  autoComplete="username"
                />
              </label>
              <label className="field">
                <span>{tr("密码")}</span>
                <input
                  type="password"
                  value={password}
                  onChange={(e) => setPassword(e.target.value)}
                  autoComplete="current-password"
                  placeholder={tr("留空使用本机 SSH 密钥")}
                />
              </label>
              {error && (
                <p className="inline-error" role="alert">
                  {localizeMessage(error)}
                </p>
              )}
              <div className="modal-actions">
                <button
                  className="button light"
                  type="button"
                  disabled={!!busy}
                  onClick={() => setConnectOpen(false)}
                >
                  {tr("取消")}
                </button>
                <button className="button primary" disabled={!!busy}>
                  {busy === "connect" ? (
                    <LoaderCircle className="spin" size={17} />
                  ) : (
                    <Plug size={16} />
                  )}
                  {busy === "connect" ? tr("连接中…") : tr("连接设备")}
                </button>
              </div>
            </form>
          </section>
        </div>
      )}
      {expanded && (
        <div className="modal-backdrop" onClick={() => setExpanded(false)}>
          <section
            className="expanded-preview"
            role="dialog"
            aria-modal="true"
            aria-label={previewName}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-heading">
              <h3>{previewName}</h3>
              <button
                className="icon-button"
                aria-label={tr("关闭放大预览")}
                onClick={() => setExpanded(false)}
              >
                <X size={21} />
              </button>
            </div>
            <div className="camera-pair">
              <CameraView url={state.preview_url} frame={state.frame} cameraCount={cameraCount} />
            </div>
          </section>
        </div>
      )}
      {logId && (
        <div className="modal-backdrop" onClick={() => setLogId("")}>
          <section
            className="log-modal"
            role="dialog"
            aria-modal="true"
            aria-label={tr("求解日志")}
            onClick={(e) => e.stopPropagation()}
          >
            <div className="modal-heading">
              <h3>{tr("求解日志")}</h3>
              <button
                className="icon-button"
                aria-label={tr("关闭日志")}
                onClick={() => setLogId("")}
              >
                <X size={20} />
              </button>
            </div>
            <pre className="log-output">{log || tr("等待日志…")}</pre>
          </section>
        </div>
      )}
    </main>
  );
}

function Root() {
  const [i18n, setI18n] = useState(initialI18n);
  React.useLayoutEffect(() => {
    document.documentElement.lang = i18n.language;
  }, [i18n]);

  return <I18nContext value={i18n}>
    <App onSwitchLanguage={() => setI18n(createI18n(i18n.language === "en" ? "zh-CN" : "en"))} />
  </I18nContext>;
}

createRoot(document.getElementById("root")!).render(<Root />);
