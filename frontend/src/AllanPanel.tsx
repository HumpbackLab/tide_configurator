import { useEffect, useState } from "react";
import { Activity, Download, Play, Square } from "lucide-react";
import "./allan.css";

export type AllanState = {
  status: "idle" | "sampling" | "stopping" | "analyzing" | "complete" | "failed" | "cancelled";
  id?: string;
  gyro?: number;
  accel?: number;
  elapsed?: number;
  seconds?: number;
  error?: string;
};
type Run = { id: string; host: string; created: string; elapsed: number; complete: boolean };
type Fit = { value: number; start: number; end: number; slope: number; method?: "effective_tail" };
type Axis = { deviation: number[]; white: Fit | null; walk: Fit | null };
type Sensor = { samples: number; rate: number; axes: Axis[]; tau: number[] };
type Report = {
  run: Run;
  sensors: { gyro: Sensor; accel: Sensor };
  complete: boolean;
  provisional?: boolean;
  parameters: Record<string, number>;
  warnings: string[];
};
type Props = {
  state?: AllanState;
  blocked: string;
  pending: boolean;
  preview: boolean;
  onStart: (minutes: number) => void;
  onStop: () => void;
  onUse: (yaml: string, name: string) => void;
};
const time = (s: number) => [Math.floor(s / 3600), Math.floor(s / 60) % 60, s % 60]
  .map(v => String(v).padStart(2, "0")).join(":");
const number = (v?: number) => v ? v.toExponential(3) : "—";
const colors = ["#0f62fe", "#008673", "#ba4e00"];
const axes = ["X", "Y", "Z"];
const base = "/api/allan";

function Chart({ data, gyro }: { data: Sensor; gyro: boolean }) {
  const title = gyro ? "陀螺仪" : "加速度计";
  const unit = gyro ? "rad/s" : "m/s²";
  const positives = data.axes.flatMap(axis => axis.deviation).filter(v => v > 0);
  const low = Math.floor(Math.log10(Math.min(...positives, 1)));
  const high = Math.max(low + 1, Math.ceil(Math.log10(Math.max(...positives, 10 ** low))));
  const left = Math.floor(Math.log10(data.tau[0]));
  const right = Math.ceil(Math.log10(data.tau[data.tau.length - 1]));
  const x = (v: number) => 60 + 432 * (Math.log10(v) - left) / (right - left);
  const y = (v: number) => 20 + 166 * (high - Math.log10(v)) / (high - low);
  const label = (fit: Fit | null) => fit
    ? <span title={`τ ${fit.start.toPrecision(3)}–${fit.end.toPrecision(3)} s，斜率 ${fit.slope.toFixed(3)}`}>
        {number(fit.value)}{fit.method === "effective_tail" && "（估算）"}
      </span>
    : "未拟合";
  return <section className="panel">
    <div className="panel-heading"><h3>{title}</h3>
      <span className="muted">{data.rate.toFixed(2)} Hz · {data.samples.toLocaleString()} 个样本</span>
    </div>
    <div className="vio-panel-body">
      <div className="allan-legend"><span>Allan 偏差（{unit}）</span>
        {axes.map((axis, i) => <b key={axis} style={{color: colors[i]}}>━ {axis}</b>)}
      </div>
      {positives.length ? <svg className="allan-chart" viewBox="0 0 524 244" role="img" aria-label={title + "三轴 Allan 偏差双对数曲线"}>
        {Array.from({length: high-low+1}, (_, i) => <g key={i} transform={`translate(0 ${y(10**(low+i))})`}>
          <line x1="60" x2="492" /><text x="50" y="4" textAnchor="end">1e{low+i}</text>
        </g>)}
        {Array.from({length: right-left+1}, (_, i) => <g key={i} transform={`translate(${x(10**(left+i))} 0)`}>
          <line y1="20" y2="186" /><text y="206" textAnchor="middle">{Number((10**(left+i)).toPrecision(2))}</text>
        </g>)}
        <text x="276" y="234" textAnchor="middle">平均时间 τ（s）</text>
        {data.axes.map((axis, i) => <path key={i} stroke={colors[i]} fill="none" strokeWidth="2"
          d={axis.deviation.map((v, j) => v > 0 ? `${j && axis.deviation[j-1] > 0 ? "L" : "M"}${x(data.tau[j])} ${y(v)}` : "").join(" ")} />)}
      </svg> : <p className="field-hint">未检测到有效波动，请检查传感器。</p>}
      <table className="allan-table">
        <thead><tr><th>轴</th><th>噪声密度 <small>{unit}/√Hz</small></th><th>零偏随机游走 <small>{gyro ? "rad/s²" : "m/s³"}/√Hz</small></th></tr></thead>
        <tbody>{data.axes.map((axis, i) => <tr key={i}><th style={{color: colors[i]}}>{axes[i]}</th>
          <td>{label(axis.white)}</td><td>{label(axis.walk)}</td></tr>)}</tbody>
      </table>
    </div>
  </section>;
}

async function load(url: string) {
  const response = await fetch(url, {cache: "no-store"});
  if (!response.ok) throw new Error("无法读取 IMU 标定结果");
  return response;
}

export function AllanPanel({ state, blocked, pending, preview, onStart, onStop, onUse }: Props) {
  const [minutes, setMinutes] = useState("900");
  const [runs, setRuns] = useState<Run[]>([]);
  const [selected, setSelected] = useState("");
  const [report, setReport] = useState<Report | null>(null);
  const [error, setError] = useState("");
  const status = state?.status || "idle";
  const sampling = status === "sampling" || status === "stopping";
  const active = sampling || status === "analyzing";
  const elapsed = state?.elapsed || 0;
  const duration = Number(minutes);
  const valid = Number.isInteger(duration) && duration >= 1 && duration <= 1440;
  const ready = status === "complete" ? state?.id : "";
  useEffect(() => {
    let current = true;
    load(base).then(r => r.json()).then((list: Run[]) => {
      if (!current) return;
      setRuns(list);
      setSelected(list[0]?.id || "");
    }).catch(e => { if (current) setError(e.message); });
    return () => { current = false; };
  }, [ready]);
  useEffect(() => {
    let current = true;
    setReport(null);
    setError("");
    if (selected) load(`${base}/${selected}/report.json`).then(r => r.json())
      .then(result => { if (current) setReport(result); })
      .catch(e => { if (current) setError(e.message); });
    return () => { current = false; };
  }, [selected]);
  const path = report && `${base}/${report.run.id}`;
  const useNoise = async () => {
    try {
      if (report?.complete) onUse(await (await load(path + "/imu.yaml")).text(),
        (report.provisional ? "LSM6DSO（含估算值） · " : "LSM6DSO · ") + new Date(report.run.created).toLocaleString("zh-CN"));
    } catch (e) { setError(String(e)); }
  };
  return <div className="allan">
    <div className="page-heading">
      <div><p className="eyebrow">IMU CALIBRATION</p><h2>IMU 静置标定</h2>
        <p>用 Allan 偏差估计陀螺仪和加速度计的噪声密度与零偏随机游走，供相机与 IMU 联合标定使用。</p></div>
      <span className={`badge ${active ? "good" : "neutral"}`}><Activity size={14} /> LSM6DSO · 标称 208 Hz</span>
    </div>
    <section className="panel">
      <div className="panel-heading"><h3>静置采样</h3><span className="mono">
        {active ? `${time(elapsed)} / ${time(state?.seconds || 0)}` : "TideSense Nano"}</span></div>
      <div className="allan-setup">
        <div className="allan-guidance">
          <strong>先让设备温度稳定，再放到无振动的桌面上。</strong>
          <p>建议连续静置 15–24 小时。短测可检查采样和曲线，通常无法估计随机游走。</p>
          <p>仅采集 IMU，保存在电脑上，约 24 MB/小时。可关闭网页，请保持电脑唤醒、本地服务运行和设备连接。</p>
          {preview && <p>开始采样会关闭当前相机预览。</p>}
        </div>
        <div className="allan-controls">
          <label className="field"><span>采样时长 <small>分钟 · 1–1440</small></span>
            <input type="number" min="1" max="1440" step="1" disabled={active || pending}
              value={active ? (state?.seconds || 0)/60 : minutes} onChange={e => setMinutes(e.target.value)} />
          </label>
          {sampling ? <button className="button danger" disabled={pending || status === "stopping"} onClick={onStop}>
            <Square size={15}/>{status === "stopping" ? "正在停止…" : elapsed < 10 ? "取消采样" : "结束采样并分析"}
          </button> : <button className="button primary" disabled={active || !!blocked || !valid || pending} onClick={() => onStart(duration)}>
            <Play size={16}/>{status === "analyzing" ? "正在分析…" : "开始静置采样"}
          </button>}
        </div>
      </div>
      {active && <div className="allan-progress" role="status">
        <progress value={elapsed} max={state?.seconds || 1} />
        <span>{status === "analyzing" ? "正在计算六轴 Allan 偏差" : !state?.gyro ? "等待传感器稳定…" : "正在采样，请保持静止"}</span>
        <span>陀螺仪 {state?.gyro?.toLocaleString()} · 加速度计 {state?.accel?.toLocaleString()}</span>
      </div>}
      {!active && (blocked || state?.error || status === "cancelled") &&
        <div className="vio-panel-footer" role="status">{state?.error || blocked || "已取消本次采样。"}</div>}
    </section>
    {error && <p role="alert" className="inline-error">{error}</p>}
    {runs.length > 0 && <section className="panel allan-result">
      <div className="panel-heading"><h3>{active ? "历史结果" : "分析结果"}</h3>
        <select aria-label="IMU 标定记录" value={selected} onChange={e => setSelected(e.target.value)}>
          {runs.map(run => <option key={run.id} value={run.id}>{new Date(run.created).toLocaleString("zh-CN")} · {run.host} · {time(run.elapsed)}</option>)}
        </select>
      </div>
      {report && <><div className="vio-panel-body">
        <strong>{!report.complete ? "仅供分析，暂不可用于联合标定" :
          report.provisional ? "初步模型，含随机游走估算值" : "六轴拟合通过"}</strong>
        {report.warnings.map(warning => <p key={warning} className="field-hint">{warning}</p>)}
        {report.complete && <p className="field-hint">每项参数取 XYZ 三轴的最大值。使用前请核对采样设备和曲线。</p>}
      </div>
      <div className="vio-panel-footer">
        {report.complete && <><button className="button primary" onClick={useNoise}>用于相机标定</button>
          <a className="button secondary" download href={path+"/imu.yaml"}><Download size={15}/>下载 IMU YAML</a></>}
        <a className="button light" download href={path+"/allan.csv"}><Download size={15}/>曲线 CSV</a>
        <a className="button light" download href={path+"/report.json"}><Download size={15}/>报告 JSON</a>
      </div></>}
    </section>}
    {report && <div className="vio-grid"><Chart data={report.sensors.gyro} gyro/><Chart data={report.sensors.accel} gyro={false}/></div>}
  </div>;
}
