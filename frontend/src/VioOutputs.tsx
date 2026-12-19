export const VIO_IMAGE_QUALITY = 49;

type Mavlink = {
  baud: number;
  system_id: number | "";
  mount_rpy_deg: (number | "")[];
};

export type VioOutputs = {
  vio_output: "off" | "pose" | "pose_images";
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

export function VioOutputFields({ value, disabled, onChange }: {
  value: VioOutputs; disabled: boolean; onChange: (options: VioOutputs) => void;
}) {
  const { vio_output, mavlink } = value;
  const ros = vio_output !== "off";
  function updateSerial(patch: Partial<Mavlink>) {
    if (mavlink) onChange({ ...value, mavlink: { ...mavlink, ...patch } });
  }

  return <div className="vio-outputs">
    <div className="vio-output-switches">
      <OutputSwitch label="ROS 2 VIO 消息" hint="位姿与跟踪状态" checked={ros} disabled={disabled}
        onChange={(enabled) => onChange({ ...value, vio_output: enabled ? "pose" : "off" })} />
      <OutputSwitch label="ROS 2 双目图像" hint={ros ? `JPEG 质量 ${value.jpeg_quality ?? VIO_IMAGE_QUALITY}` : "需开启 ROS 2 VIO"}
        checked={vio_output === "pose_images"} disabled={disabled || !ros}
        onChange={(enabled) => onChange({ ...value, vio_output: enabled ? "pose_images" : "pose" })} />
      <OutputSwitch label="串口 MAVLink" hint="UART1 · ODOMETRY" checked={!!mavlink} disabled={disabled}
        onChange={(enabled) => onChange({ ...value, mavlink: enabled
          ? { baud: 115200, system_id: 1, mount_rpy_deg: ["", "", ""] } : null })} />
    </div>
    {mavlink && <div className="vio-serial">
      <div className="vio-serial-row">
        <label className="field">
          <span>波特率 · /dev/ttyS1</span>
          <select disabled={disabled} value={mavlink.baud}
            onChange={(e) => updateSerial({ baud: Number(e.target.value) })}>
            {[115200, 230400, 460800, 921600].map((baud) => <option key={baud}>{baud}</option>)}
          </select>
        </label>
        <label className="field">
          <span>飞控系统 ID</span>
          <input type="number" min="1" max="255" required disabled={disabled} value={mavlink.system_id}
            onChange={(e) => updateSerial({ system_id: e.target.value === "" ? "" : e.target.valueAsNumber })} />
        </label>
      </div>
      <div className="vio-serial-presets">
        <span>左目安装角度（°）</span>
        {!disabled && <>
          <button type="button" onClick={() => updateSerial({ mount_rpy_deg: [0, 0, 0] })}>前视正立</button>
          <button type="button" onClick={() => updateSerial({ mount_rpy_deg: [0, -90, 0] })}>下视，图像上方朝机头</button>
        </>}
      </div>
      <div className="vio-serial-row">
        {["Roll", "Pitch", "Yaw"].map((axis, i) => <label className="field" key={axis}>
          <span>{axis}</span>
          <input type="number" min="-180" max="180" step="any" required disabled={disabled}
            value={mavlink.mount_rpy_deg[i]} onChange={(e) => {
              const angles = [...mavlink.mount_rpy_deg];
              angles[i] = e.target.value === "" ? "" : e.target.valueAsNumber;
              updateSerial({ mount_rpy_deg: angles });
            }} />
        </label>)}
      </div>
    </div>}
    {!ros && <p className="field-hint">{mavlink
      ? "仅通过串口输出，网页不显示实时轨迹和图像。"
      : "所有输出已关闭，VIO 仍会运行。"}</p>}
  </div>;
}
