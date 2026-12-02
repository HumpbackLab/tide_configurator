import { useEffect, useMemo, useRef, useState } from "react";
import { Download, LoaderCircle, Play, Sun, Waves } from "lucide-react";
import { displayEnvelope, exposureAverage, simulateLight, type LightModel, type LightPoint } from "./lightModel";

type Measurement = {
  id: string; created: string; host: string; sampling_hz: number; sample_count: number; duration_s: number;
  frequency_hz: number; period_ms: number; fundamental_r2: number; waveform_r2: number; missing_edges: number;
  model: LightModel; samples: [number, number][]; fit: [number, number][]; recommended_phase: number;
  restored_profile: string;
};
type Status = { state: "idle" | "running" | "complete" | "failed"; stage: string; error?: string; result?: Measurement | null };
const stages: Record<string, string> = { queued: "准备测光", stopping: "暂停当前 UVC", capturing: "采集灯光波形",
  restoring: "恢复原 UVC 输出", downloading: "取回测光数据", analyzing: "拟合频率与波形", complete: "测光完成" };
const BLUE = "#28769a", ORANGE = "#d77a40", GREEN = "#198038";
async function request(method: "GET" | "POST" = "GET"): Promise<Status> {
  const response = await fetch("/api/startup/light-meter", { method });
  const value = await response.json();
  if (!response.ok) throw new Error(value.detail || "测光请求失败");
  return value;
}

function Chart({ series, xmax, ymin, ymax, xlabel, windows = [], tooltip = false }:
  { series: { name: string; color: string; points: LightPoint[]; dots?: boolean; dashed?: boolean }[];
    xmax: number; ymin: number; ymax: number; xlabel: string;
    windows?: { start: number; end: number }[]; tooltip?: boolean }) {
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
      {windows.length > 0 && <span><i className="light-window-key" />曝光窗口</span>}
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
      <text x={left} y={11}>等效亮度</text>
    </svg>
  </div>;
}

function Slider({ label, value, min, max, step, unit, onChange }:
  { label: string; value: number; min: number; max: number; step: number; unit: string; onChange: (value: number) => void }) {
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
    <input aria-label={`${label}滑块`} type="range" value={value} min={min} max={max} step={step}
      onChange={event => onChange(Number(event.target.value))} />
    <span className="light-range"><small>{min} {unit}</small><small>{Number(max.toFixed(3))} {unit}</small></span>
  </div>;
}

export function LightMeter({ connected, disabled = false, host }:
  { connected: boolean; disabled?: boolean; host?: string }) {
  const [status, setStatus] = useState<Status>({ state: "idle", stage: "" });
  const [error, setError] = useState("");
  const [fps, setFps] = useState(50);
  const [exposure, setExposure] = useState(1);
  const [phase, setPhase] = useState(0);
  const [seconds, setSeconds] = useState(10);
  const [initialized, setInitialized] = useState("");
  const result = status.result;
  const running = status.state === "running";
  useEffect(() => {
    let active = true;
    const refresh = () => request().then(value => { if (active) { setStatus(value); setError(""); } })
      .catch(reason => { if (active) setError(reason instanceof Error ? reason.message : String(reason)); });
    refresh();
    const timer = setInterval(refresh, 1200);
    return () => { active = false; clearInterval(timer); };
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
    setError("");
    setStatus(current => ({ ...current, state: "running", stage: "queued", error: "" }));
    try {
      const next = await request("POST");
      setStatus(current => ({ ...current, ...next }));
    } catch (reason) {
      setStatus(current => ({ ...current, state: "failed" }));
      setError(reason instanceof Error ? reason.message : String(reason));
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
  return <section className="panel light-meter-panel" aria-label="灯光测量与曝光仿真">
    <div className="panel-heading light-heading"><div><p className="eyebrow">LIGHT METER</p><h2><Sun size={19} />灯光测量与曝光仿真</h2>
      <p className="field-hint">先测量灯光，再比较不同帧率和曝光时间下的帧间亮度。</p></div>
      <button type="button" className="button primary" disabled={!connected || disabled || running} onClick={start}>
        {running ? <LoaderCircle size={16} className="spin" /> : <Play size={16} />}{running ? "正在测光…" : "开始测光"}
      </button></div>
    <div className="light-body">
      <p className="field-hint">测光使用左目 640×32，约 990 fps。期间短暂停止 UVC，结束后恢复原输出；请保持取景和灯光稳定。</p>
      {!connected && <p className="field-hint">连接相机后可点击“开始测光”。已有测光结果仍可用于仿真。</p>}
      {disabled && !running && <p className="field-hint">请先关闭网页相机预览、录制或 VIO，并等待其他设备操作完成。</p>}
      {running && <div className="light-progress" role="status"><LoaderCircle size={15} className="spin" />{stages[status.stage] || "测光处理中"}<span>通常约 30 秒</span></div>}
      {(error || status.error) && <p className="inline-error" role="alert">{error || status.error}</p>}
      {result && status.state === "failed" && <p className="field-hint">本次测光未得到可用结果。下方保留上次成功测量的曲线，时间标注见数据旁。</p>}
      {result && running && <p className="field-hint">新测量完成前，下方显示上一次测光结果。</p>}
      {!result && !running && <div className="light-empty"><Waves size={34} strokeWidth={1} /><h3>从一段真实测量开始</h3>
        <p>点击“开始测光”，获取实测波形、拟合曲线和曝光仿真。</p></div>}
      {result && prediction && chartData && <>
        <div className="light-metrics">
          <div><span>主要频闪频率</span><strong>{result.frequency_hz.toFixed(3)} <small>Hz</small></strong></div>
          <div><span>灯光周期</span><strong>{result.period_ms.toFixed(3)} <small>ms</small></strong></div>
          <div><span>实测采样率</span><strong>{result.sampling_hz.toFixed(2)} <small>fps</small></strong></div>
          <div><span>波形拟合 R²</span><strong>{result.waveform_r2.toFixed(3)}</strong></div>
        </div>
        <div className="light-source"><span>{result.sample_count.toLocaleString()} 个样本 · {result.duration_s.toFixed(2)} s · {result.missing_edges} 个 FSIN 缺口</span>
          <span>{new Date(result.created).toLocaleString("zh-CN", { hour12: false })}</span>
          <button type="button" className="light-link" onClick={download}><Download size={13} />导出测光 CSV</button></div>
        {result.host !== host && connected && <p className="light-notice">当前显示此前设备 {result.host} 的测量，请重新测光更新。</p>}
        {result.restored_profile === "400p40" && <p className="field-hint">本次测光结束时输出为 40 fps；可在开机启动模块确认档位。</p>}
        <div className="light-controls">
          <Slider label="帧率" value={fps} min={1} max={240} step={.001} unit="fps" onChange={value => {
            setFps(value); setExposure(current => Math.min(current, 1000 / value));
          }} />
          <Slider label="曝光时间" value={exposure} min={.1} max={Math.min(50, 1000 / fps)} step={.001} unit="ms" onChange={setExposure} />
          <Slider label="曝光中心相位" value={phase} min={0} max={360} step={.1} unit="°" onChange={setPhase} />
          <Slider label="观察时长" value={seconds} min={1} max={60} step={.5} unit="s" onChange={setSeconds} />
        </div>
        <div className="light-presets"><span>快速比较</span>
          <button type="button" className="button light" onClick={() => preset(true)}>整周期曝光 · {result.period_ms.toFixed(2)} ms</button>
          <button type="button" className="button light" onClick={() => preset(false)}>同步短曝光 · 1 ms</button>
          <span className="field-hint">仅改变仿真，不写入设备</span></div>
        <div className="light-plot-heading"><h3>实测波形与曝光窗口</h3><span>放大前 80 ms · 拟合使用全部样本</span></div>
        <Chart series={[{ name: "实测亮度", color: BLUE, points: chartData.raw, dots: true },
          { name: "周期拟合曲线", color: ORANGE, points: chartData.fitted },
          { name: "预测每帧曝光均值", color: GREEN, points: chartData.predicted, dots: true }]}
          xmax={80} ymin={chartData.ymin} ymax={chartData.ymax} xlabel="时间（ms）" windows={chartData.windows} tooltip />
        <div className="light-plot-heading"><h3>预测逐帧亮度</h3><span>绿色折线越平，帧间亮度越稳定</span></div>
        <div className={`light-verdict ${prediction.peakToPeakPercent < 2 ? "stable" : "variable"}`}>
          <strong>{prediction.peakToPeakPercent < 2 ? "模型预测：帧间亮度较稳定" : "模型预测：存在帧间亮度波动"}</strong>
          <span>峰峰波动 / 均值 <b>{prediction.peakToPeakPercent.toFixed(2)}%</b></span>
          <span>亮度变异系数 <b>{prediction.cvPercent.toFixed(2)}%</b></span>
        </div>
        <Chart series={[{ name: `${fps.toFixed(3)} fps · ${exposure.toFixed(3)} ms`, color: GREEN, points: prediction.points,
          dots: prediction.points.length < 90 }]} xmax={seconds} ymin={chartData.ymin} ymax={chartData.ymax} xlabel="时间（s）" tooltip />
        <p className="light-footnote">在 40–400 Hz 范围拟合稳定周期，按整个曝光窗口计算平均光强，并补偿测光曝光的积分响应。仿真假定灯光保持该周期，不代表改参后的绝对灰度；增益、过曝和运动模糊需实机复测。短于 0.491 ms 的曝光与高于当前采样范围的 PWM 无法由本次测量充分验证。2% 为此处的波动提示阈值，并非视觉频闪标准。</p>
      </>}
    </div>
  </section>;
}
