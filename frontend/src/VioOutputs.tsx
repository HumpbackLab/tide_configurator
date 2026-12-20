import { useI18n } from "./i18n";
import { MountDiagram } from "./MountDiagram";
import { directionName, mountAxes, mountChoices, views, type OutputFrame } from "./mountAxes";

export const VIO_IMAGE_QUALITY = 49;

type Mavlink = {
  baud: number;
  system_id: number | "";
};

export type VioOutputs = {
  vio_output: "off" | "pose" | "pose_images";
  output_frame?: OutputFrame;
  mount_rpy_deg?: (number | "")[] | null;
  mavlink?: Mavlink | null;
  jpeg_quality?: number;
};

function OutputSwitch({ label, hint, checked, disabled, onChange }: {
  label: string; hint: string; checked: boolean; disabled: boolean; onChange: (enabled: boolean) => void;
}) {
  return <label className={`vio-output-toggle ${disabled ? "disabled" : ""}`}>
    <input type="checkbox" aria-label={label} checked={checked} disabled={disabled}
      onChange={(event) => onChange(event.target.checked)} />
    <span className="vio-switch" aria-hidden="true" />
    <span className="vio-output-toggle-copy"><strong>{label}</strong><small>{hint}</small></span>
  </label>;
}

export function VioOutputFields({ value, inverted, disabled, onChange }: {
  value: VioOutputs; inverted: boolean | null | undefined; disabled: boolean; onChange: (options: VioOutputs) => void;
}) {
  const { tr, localizeMessage } = useI18n();
  const { vio_output, mavlink, output_frame } = value;
  const mount = value.mount_rpy_deg ?? ["", "", ""];
  const axes = mountAxes(mount, !!inverted);
  const facing = axes ? directionName(axes.forward) : "";
  const ports = axes ? directionName(axes.ports) : "";
  const choices = mountChoices(facing, !!inverted);
  function selectMount(direction: string, edge: string) {
    const options = mountChoices(direction, !!inverted);
    const choice = options.find(o => o.name === edge) ?? options[0];
    if (choice) onChange({ ...value, mount_rpy_deg: choice.angles });
  }
  const ros = vio_output !== "off";
  function updateSerial(patch: Partial<Mavlink>) {
    if (mavlink) onChange({ ...value, mavlink: { ...mavlink, ...patch } });
  }

  return <div className="vio-outputs">
    <div className="vio-output-switches">
      <OutputSwitch label={tr("ROS 2 VIO 消息")} hint={tr("位姿与跟踪状态")} checked={ros} disabled={disabled}
        onChange={(enabled) => onChange({ ...value, vio_output: enabled ? "pose" : "off" })} />
      <OutputSwitch label={tr("ROS 2 双目图像")} hint={ros ? tr("JPEG 质量 {0}", value.jpeg_quality ?? VIO_IMAGE_QUALITY) : tr("需开启 ROS 2 VIO")}
        checked={vio_output === "pose_images"} disabled={disabled || !ros}
        onChange={(enabled) => onChange({ ...value, vio_output: enabled ? "pose_images" : "pose" })} />
      <OutputSwitch label={tr("串口 MAVLink")} hint="UART1 · ODOMETRY" checked={!!mavlink} disabled={disabled}
        onChange={(enabled) => onChange({ ...value,
          mavlink: enabled ? { baud: 115200, system_id: 1 } : null })} />
    </div>
    {output_frame ? <label className="field">
      <span>{tr("输出坐标系 · ROS 2 和 MAVLink 共用")}</span>
      <select disabled={disabled} value={output_frame}
        onChange={(e) => onChange({ ...value, output_frame: e.target.value as VioOutputs["output_frame"] })}>
        <option value="frd">{tr("FRD · 前、右、下（PX4 推荐）")}</option>
        <option value="flu">{tr("FLU · 前、左、上")}</option>
      </select>
    </label> : <p className="mount-explanation">{tr("当前进程未配置机体坐标系。")}</p>}
    {output_frame === "flu" && mavlink && <p className="field-hint">
      {tr("部分 PX4 版本不会转换 FLU 姿态，接入 PX4 建议选择 FRD。")}
    </p>}
    {mavlink && <div className="vio-serial">
      <div className="vio-serial-row">
        <label className="field">
          <span>{tr("波特率 · /dev/ttyS1")}</span>
          <select disabled={disabled} value={mavlink.baud}
            onChange={(e) => updateSerial({ baud: Number(e.target.value) })}>
            {[115200, 230400, 460800, 921600].map((baud) => <option key={baud}>{baud}</option>)}
          </select>
        </label>
        <label className="field">
          <span>{tr("飞控系统 ID")}</span>
          <input type="number" min="1" max="255" required disabled={disabled} value={mavlink.system_id}
            onChange={(e) => updateSerial({ system_id: e.target.value === "" ? "" : e.target.valueAsNumber })} />
        </label>
      </div>
    </div>}
    {output_frame && <div className="vio-serial">
      {inverted == null ? <p className="mount-explanation">
        {inverted === null ? tr("无法读取相机倒置设置，请手动填写安装角。") : tr("正在读取相机方向…")}
      </p> : <div className="vio-serial-row">
        <label className="field">
          <span>{tr("双目朝向")}</span>
          <select disabled={disabled} value={facing} onChange={e => selectMount(e.target.value, ports)}>
            {!facing && <option value="" disabled>{axes ? tr("自定义") : tr("请选择")}</option>}
            {views.map(v => <option key={v.name} value={v.name}>{localizeMessage(v.name)}</option>)}
          </select>
        </label>
        <label className="field">
          <span>{tr("USB / SD 开口朝向")}</span>
          <select disabled={disabled || !facing} value={facing && ports} onChange={e => selectMount(facing, e.target.value)}>
            {(!ports || !facing) && <option value="" disabled>{axes ? tr("自定义") : tr("请先选择双目朝向")}</option>}
            {choices.map(c => <option key={c.name} value={c.name}>{localizeMessage(c.name)}</option>)}
          </select>
        </label>
      </div>}
      <p className="mount-explanation">{tr("左右以机体自身为准。安装角（°）可手动填写，统一按 FRD 计算。")}</p>
      <div className="vio-serial-row">
        {["Roll", "Pitch", "Yaw"].map((axis, i) => <label className="field" key={axis}>
          <span>{axis}</span>
          <input type="number" min="-180" max="180" step="any" required disabled={disabled}
            value={mount[i]} onChange={(e) => {
              const angles = [...mount];
              angles[i] = e.target.value === "" ? "" : e.target.valueAsNumber;
              onChange({ ...value, mount_rpy_deg: angles });
            }} />
        </label>)}
      </div>
      <MountDiagram angles={mount} frame={output_frame} inverted={inverted} />
    </div>}
    {!ros && <p className="field-hint">{mavlink
      ? tr("仅通过串口输出，网页不显示实时轨迹和图像。")
      : tr("所有输出已关闭，VIO 仍会运行。")}</p>}
  </div>;
}
