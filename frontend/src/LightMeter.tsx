import { useI18n } from "./i18n";
import { useEffect, useMemo, useRef, useState } from "react";
import { Download, LoaderCircle, Play } from "lucide-react";
import { displayEnvelope, exposureAverage, simulateLight, type LightModel, type LightPoint } from "./lightModel";

type Measurement = {
  id: string; created: string; host: string; missing_edges: number;
  frequency_hz: number; period_ms: number;
  model: LightModel; samples: [number, number][]; recommended_phase: number;
  restored_profile: string;
};
type Status = { state: "idle" | "running" | "complete" | "failed"; stage: string; error?: string; result?: Measurement | null };
const stages: Record<string, string> = { queued: "准备测光", stopping: "暂停当前 UVC", capturing: "采集灯光波形",
  restoring: "恢复原 UVC 输出", downloading: "取回测光数据", analyzing: "拟合频率与波形", complete: "测光完成" };
const BLUE = "#28769a", ORANGE = "#d77a40", GREEN = "#198038";
async function request(method: "GET" | "POST", cancel?: AbortSignal): Promise<Status> {
  const timeout = AbortSignal.timeout(8000);
  const signal = cancel ? AbortSignal.any([cancel, timeout]) : timeout;
  const response = await fetch("/api/startup/light-meter", { method, signal });
  const value = await response.json();
  if (!response.ok) throw new Error(value.detail || "测光请求失败");
  return value;
}

function Chart({ series, xmax, ymin, ymax, xlabel, windows = [], tooltip = false }:
  { series: { name: string; color: string; points: LightPoint[]; dots?: boolean; dashed?: boolean }[];
    xmax: number; ymin: number; ymax: number; xlabel: string;
    windows?: { start: number; end: number }[]; tooltip?: boolean }) {
  const { tr } = useI18n();
  const [hover, setHover] = useState<LightPoint | null>(null);
  const container = useRef<HTMLDivElement>(null);
  const [width, setWidth] = useState(1000);
  useEffect(() => {
    if (!container.current) return;
    const observer = new ResizeObserver(entries => setWidth(Math.max(280, Math.round(entries[0].contentRect.width))));
    observer.observe(container.current);
    return () => observer.disconnect();
  }, []);
  const w = width, h = 250, left = 45, right = 16, top = 18, bottom = 38;
  const x = (n: number) => left + n / xmax * (w - left - right);
  const y = (n: number) => h - bottom - (n - ymin) / (ymax - ymin) * (h - top - bottom);
  return <div className="light-chart" ref={container}>
    <div className="light-legend">{series.map(item => <span key={item.name}>
      <i style={{ background: item.color }} />{item.name}</span>)}
      {windows.length > 0 && <span><i className="light-window-key" />{tr("曝光窗口")}</span>}
      {hover && <output>{hover.x.toFixed(3)} {xlabel.includes("ms") ? "ms" : "s"} · {hover.y.toFixed(2)}</output>}
    </div>
    <svg viewBox={`0 0 ${w} ${h}`} role="img" aria-label={series.map(item => item.name).join("、")}
      onPointerLeave={() => setHover(null)} onPointerMove={event => {
        if (!tooltip) return;
        const bounds = event.currentTarget.getBoundingClientRect();
        const value = Math.max(0, Math.min(xmax, ((event.clientX - bounds.left) / bounds.width * w - left) / (w - left - right) * xmax));
        const points = series[series.length - 1].points;
        if (points.length) setHover(points.reduce((a, b) => Math.abs(a.x - value) < Math.abs(b.x - value) ? a : b));
      }}>
      {Array.from({ length: 5 }, (_, i) => {
        const value = ymin + (ymax - ymin) * i / 4;
        return <g key={`y-${i}`}><line x1={left} x2={w - right} y1={y(value)} y2={y(value)} className="light-grid" />
          <text x={left - 10} y={y(value) + 4} textAnchor="end">{value.toFixed(0)}</text></g>;
      })}
      {windows.map((window, index) => <rect key={index} x={x(Math.max(0, window.start))} y={top}
        width={Math.max(0, x(Math.min(xmax, window.end)) - x(Math.max(0, window.start)))} height={h - top - bottom}
        fill={GREEN} fillOpacity=".07" stroke={GREEN} strokeOpacity=".13" />)}
      {Array.from({ length: 6 }, (_, i) => <g key={`x-${i}`}>
        <text x={x(xmax * i / 5)} y={h - bottom + 20} textAnchor="middle">{(xmax * i / 5).toFixed(xmax < 1 ? 2 : 1)}</text>
      </g>)}
      {series.map(item => <g key={item.name}>
        <path d={displayEnvelope(item.points).map((p, i) => `${i ? "L" : "M"}${x(p.x).toFixed(2)},${y(p.y).toFixed(2)}`).join(" ")}
          fill="none" stroke={item.color} strokeWidth={item.dots ? 1.2 : 2.2} strokeDasharray={item.dashed ? "6 4" : undefined} />
        {item.dots && item.points.length <= 500 && item.points.map((p, i) =>
          <circle key={i} cx={x(p.x)} cy={y(p.y)} r={3} fill={item.color} />)}
      </g>)}
      {hover && <line x1={x(hover.x)} x2={x(hover.x)} y1={top} y2={h - bottom} stroke="#666" strokeDasharray="4 4" />}
      <text x={(w + left) / 2} y={h - 2} textAnchor="middle">{xlabel}</text>
      <text x={left} y={11}>{tr("等效亮度")}</text>
    </svg>
  </div>;
}

function Slider({ label, value, min, max, step, unit, onChange }:
  { label: string; value: number; min: number; max: number; step: number; unit: string; onChange: (value: number) => void }) {
  const { tr } = useI18n();
  const [draft, setDraft] = useState<string | null>(null);
  return <div className="light-slider" role="group" aria-label={label}>
    <span className="light-param-name">{label}</span>
    <span className="light-number"><input type="number" aria-label={label}
      value={draft ?? Number(value.toFixed(4))} min={min} max={max} step={step}
      onChange={event => {
        const input = event.currentTarget;
        setDraft(input.value);
        const n = input.valueAsNumber;
        if (n >= min && n <= max) onChange(n);
      }}
      onBlur={event => {
        const n = event.currentTarget.valueAsNumber;
        if (draft !== null && Number.isFinite(n)) onChange(Math.max(min, Math.min(max, n)));
        setDraft(null);
      }}
      onKeyDown={event => {
        if (event.key === "Enter") event.currentTarget.blur();
      }} />{unit}</span>
    <input aria-label={tr("{0}滑块", label)} type="range" value={value} min={min} max={max} step={step}
      onChange={event => onChange(Number(event.target.value))} />
    <span className="light-range"><small>{min} {unit}</small><small>{Number(max.toFixed(3))} {unit}</small></span>
  </div>;
}

export function LightMeter({ connected, disabled = false, host }:
  { connected: boolean; disabled?: boolean; host?: string }) {
  const { tr, localizeMessage, language } = useI18n();
  const [status, setStatus] = useState<Status>({ state: "idle", stage: "" });
  const [error, setError] = useState("");
  const [pollError, setPollError] = useState("");
  const poll = useRef<AbortController | null>(null);
  const starting = useRef(false);
  const [fps, setFps] = useState(50);
  const [exposure, setExposure] = useState(1);
  const [phase, setPhase] = useState(0);
  const [seconds, setSeconds] = useState(10);
  const [initialized, setInitialized] = useState("");
  const result = status.result;
  const running = status.state === "running";
  useEffect(() => {
    let active = true;
    let timer: ReturnType<typeof setTimeout>;
    async function refresh() {
      if (starting.current) {
        timer = setTimeout(refresh, 1200);
        return;
      }
      const controller = new AbortController();
      poll.current = controller;
      try {
        const value = await request("GET", controller.signal);
        if (controller.signal.aborted) return;
        setStatus(value);
        setPollError("");
        if (value.state === "running") setError("");
      } catch (reason) {
        if (!controller.signal.aborted) setPollError(reason instanceof Error ? reason.message : String(reason));
      } finally {
        if (poll.current === controller) poll.current = null;
        if (active) timer = setTimeout(refresh, 1200);
      }
    }
    void refresh();
    return () => { active = false; clearTimeout(timer); poll.current?.abort(); };
  }, []);
  useEffect(() => {
    if (result && initialized !== result.id) {
      setPhase(result.recommended_phase * 360);
      setInitialized(result.id);
    }
  }, [result, initialized]);
  const prediction = useMemo(() => result ? simulateLight(result.model, fps, exposure, phase / 360, seconds) : null,
    [result, fps, exposure, phase, seconds]);
  const chartData = useMemo(() => {
    if (!result) return null;
    const raw = result.samples.filter(point => point[0] <= 80).map(([x, y]) => ({ x, y }));
    const fitted = Array.from({ length: 641 }, (_, i) => ({ x: i / 8,
      y: exposureAverage(result.model, i / 8000 * result.frequency_hz, result.model.measurement_exposure_ms) }));
    const frames = Array.from({ length: Math.ceil(.08 * fps) + 1 }, (_, i) => i / fps * 1000 + phase / 360 * result.period_ms)
      .filter(center => center <= 80);
    const predicted = frames.map(center => ({ x: center, y: exposureAverage(result.model, center / 1000 * result.frequency_hz, exposure) }));
    const values = [...raw.map(point => point.y), ...fitted.map(point => point.y), ...predicted.map(point => point.y),
      ...(prediction ? [prediction.min, prediction.max] : [])];
    const low = Math.min(...values), high = Math.max(...values), pad = Math.max(2, (high - low) * .13);
    return { raw, fitted, predicted, ymin: Math.max(0, low - pad), ymax: high + pad,
      windows: frames.map(center => ({ start: center - exposure / 2, end: center + exposure / 2 })) };
  }, [result, fps, phase, exposure, prediction]);

  async function start() {
    if (starting.current) return;
    starting.current = true;
    poll.current?.abort();
    setError("");
    setPollError("");
    setStatus(current => ({ ...current, state: "running", stage: "queued", error: "" }));
    try {
      const next = await request("POST");
      setStatus(current => ({ ...current, ...next }));
    } catch (reason) {
      setStatus(current => ({ ...current, state: "failed" }));
      setError(reason instanceof Error ? reason.message : String(reason));
    } finally {
      starting.current = false;
    }
  }
  function preset(longExposure: boolean) {
    if (!result) return;
    const target = result.frequency_hz / 2;
    setFps(target);
    setExposure(longExposure ? result.period_ms : Math.min(1, 1000 / target));
    setPhase(result.recommended_phase * 360);
  }
  function download() {
    if (!result) return;
    const csv = "elapsed_ms,measured_gray\n" + result.samples.map(point => point.join(",")).join("\n");
    const url = URL.createObjectURL(new Blob(["\uFEFF", csv], { type: "text/csv;charset=utf-8" }));
    const link = document.createElement("a"); link.href = url; link.download = `light-meter-${result.id}.csv`; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  }
  return <section className="panel light-meter-panel" aria-label={tr("灯光测量与曝光仿真")}>
    <div className="light-body">
      <div className="light-toolbar">
        <button type="button" className="button primary" disabled={!connected || disabled || running} onClick={start}>
          {running ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}{running ? tr("正在测光…") : tr("开始测光")}
        </button>
        {running ? <p className="field-hint" role="status">{localizeMessage(stages[status.stage]) || tr("测光处理中")}</p> :
          <p className="field-hint">{!connected ? tr("连接相机后即可测光。") :
            disabled ? tr("请先结束预览、录制、VIO 或其他设备操作。") : tr("测光会短暂停止 UVC。请保持相机和灯光稳定。")}</p>}
      </div>
      {(error || status.error || pollError) && <p className="inline-error" role="alert">{localizeMessage(error || status.error || pollError)}</p>}
      {result && prediction && chartData && <>
        <div className="light-measurement">
          <div>
            <span>{running || status.state === "failed" ? tr("上次测光频率") : tr("灯光频率")} <strong>{result.frequency_hz.toFixed(2)} Hz</strong></span>
            <span className="field-hint">{tr("周期")} {result.period_ms.toFixed(2)} ms · {new Date(result.created).toLocaleString(language, { hour12: false })}</span>
          </div>
          <button type="button" className="light-link" onClick={download}><Download size={14} />{tr("导出 CSV")}</button>
        </div>
        {result.host !== host && connected && <p className="light-notice">{tr("当前显示此前设备")} {result.host} {tr("的测量，请重新测光更新。")}</p>}
        {result.restored_profile === "400p40" && <p className="light-notice">{tr("本次测光结束时，UVC 输出为 40 fps。")}</p>}
        <section className="light-settings" aria-label={tr("曝光设置")}>
          <div className="light-section-heading"><h3>{tr("曝光设置")}</h3><span className="field-hint">{tr("仅用于仿真")}</span></div>
          <div className="light-controls">
            <Slider label={tr("帧率")} value={fps} min={1} max={240} step={.001} unit="fps" onChange={value => {
              setFps(value); setExposure(current => Math.min(current, 1000 / value));
            }} />
            <Slider label={tr("曝光时间")} value={exposure} min={.1} max={Math.min(50, 1000 / fps)} step={.001} unit="ms" onChange={setExposure} />
          </div>
          <div className="light-presets">
            <button type="button" className="button light" onClick={() => preset(true)}>{tr("整周期曝光 ·")} {result.period_ms.toFixed(2)} ms</button>
            <button type="button" className="button light" onClick={() => preset(false)}>{tr("同步短曝光 · 1 ms")}</button>
          </div>
          <details className="light-details light-phase-settings">
            <summary>{tr("调整曝光相位")}</summary>
            <Slider label={tr("曝光中心相位")} value={phase} min={0} max={360} step={.1} unit="°" onChange={setPhase} />
          </details>
        </section>
        <section className="light-prediction" aria-labelledby="light-prediction-title">
          <div className="light-prediction-heading">
            <div><h3 id="light-prediction-title">{tr("预测逐帧亮度")}</h3><p className="field-hint">{tr("曲线越平，帧间亮度越稳定。")}</p></div>
            <Slider label={tr("观察时长")} value={seconds} min={1} max={60} step={.5} unit="s" onChange={setSeconds} />
          </div>
          <div className={`light-verdict ${prediction.peakToPeakPercent < 2 ? "stable" : "variable"}`}>
            <strong>{prediction.peakToPeakPercent < 2 ? tr("亮度较稳定") : tr("亮度有波动")}</strong>
            <span>{tr("波动幅度")} <b>{prediction.peakToPeakPercent.toFixed(2)}%</b></span>
          </div>
          <Chart series={[{ name: tr("预测亮度"), color: GREEN, points: prediction.points,
            dots: prediction.points.length < 90 }]} xmax={seconds} ymin={chartData.ymin} ymax={chartData.ymax} xlabel={tr("时间（s）")} tooltip />
        </section>
        <details className="light-details light-waveform">
          <summary>{tr("查看实测波形与曝光窗口")}</summary>
          <p className="field-hint">{tr("显示前 80 ms。")}{result.missing_edges > 0 && tr(" 采样中有 {0} 个同步缺口。", result.missing_edges)}</p>
          <Chart series={[{ name: tr("实测亮度"), color: BLUE, points: chartData.raw, dots: true },
            { name: tr("灯光拟合"), color: ORANGE, points: chartData.fitted },
            { name: tr("预测帧亮度"), color: GREEN, points: chartData.predicted, dots: true }]}
            xmax={80} ymin={chartData.ymin} ymax={chartData.ymax} xlabel={tr("时间（ms）")} windows={chartData.windows} tooltip />
        </details>
      </>}
    </div>
  </section>;
}
