import { useI18n, type I18n } from "./i18n";
import { Rotate3D } from "lucide-react";
import { useState } from "react";
import { boardView, mountAxes, vehicleAxes, type Direction, type OutputFrame } from "./mountAxes";

const lens = "#0f62fe";
const edge = "#b65000";

// The same isometric projection as the airframe below, after quarter turns about Z.
function project([x, y, z]: Direction, view: number, length: number) {
  for (let i = 0; i < view; i++) [x, y] = [-y, x];
  return [(y - x) * length / Math.sqrt(2), (2 * z - x - y) * length / Math.sqrt(6)];
}

function Arrow({ point: [x, y], color }: { point: number[]; color: string }) {
  const size = Math.hypot(x, y);
  const angle = Math.atan2(y, x) * 180 / Math.PI;
  return size < 15
    ? <circle r="8" stroke={color} strokeWidth="3" fill="none" />
    : <path transform={`rotate(${angle})`} fill={color} stroke="white" strokeWidth="1.5"
        d={`M0 -3 H${size - 10} V-7 L${size} 0 l-10 7 V3 H0 Z`} />;
}

function heading(tr: I18n["tr"], [x, y, z]: Direction) {
  const names = [[x, tr("机头"), tr("机尾")], [y, tr("右侧"), tr("左侧")], [z, tr("下方"), tr("上方")]] as const;
  return names.filter(([v]) => Math.abs(v) > 1e-8).map(([v, pos, neg]) => v > 0 ? pos : neg).join(" · ");
}

function StereoBoard({ forward, ports }: { forward: Direction; ports: Direction }) {
  const { tr } = useI18n();
  const { rotation, vertical } = boardView(forward, ports);
  const caption = vertical ? tr("正对镜头看 · 图上方为机头") : tr("正对镜头看 · 图上方为机体上方");
  return <div className="mount-board">
    <svg viewBox="-86 -82 172 164" role="img" aria-label={tr("{0}，USB 和 SD 卡槽开口朝{1}", caption, heading(tr, ports))}>
      <g transform={`rotate(${rotation})`}>
        <rect x="-72" y="-26" width="144" height="52" rx="6" fill="#147661" stroke="#0a5447" />
        {[-1, 1].map(sign => <g key={sign}>
          <circle cx={sign * 65} cy="-19" r="3" fill="#f6f9fd" stroke="#e3ba74" strokeWidth="2" />
          <circle cx={sign * 65} cy="19" r="3" fill="#f6f9fd" stroke="#e3ba74" strokeWidth="2" />
          <circle cx={sign * 48} r="17" fill="#17263a" stroke="#364f62" strokeWidth="3" />
          <circle cx={sign * 48} r="10" fill="#071b32" stroke="#618eb0" />
          <circle cx={sign * 48 - 3} cy="-3" r="3" fill="#78bbff" />
        </g>)}
        <rect x="-23" y="-28" width="21" height="16" rx="1" fill="#d6e3ec" />
        <rect x="5" y="-28" width="17" height="13" rx="3" fill="#d6e3ec" />
        <path d="M-23 -27 H-2 M6 -27 H21" stroke={edge} strokeWidth="3" />
        <rect x="-8" y="-6" width="16" height="16" fill="#213744" />
        {["SD", "USB"].map((name, i) => <g key={name} transform={`translate(${i ? 14 : -13} -28)`}>
          <path d={`M0 0 L${i ? 10 : -10} -13`} stroke={edge} />
          <text transform={`translate(${i ? 10 : -10} -28) rotate(${-rotation})`}
            fill={edge} fontWeight="600" fontSize="13" textAnchor="middle" y="4">{name}</text>
        </g>)}
      </g>
    </svg>
    <span>{caption}</span>
  </div>;
}

export function MountDiagram({ angles, frame, inverted }: {
  angles: (number | "")[]; frame: OutputFrame; inverted: boolean | null | undefined;
}) {
  const { tr, localizeMessage } = useI18n();
  const [view, setView] = useState(0);
  const axes = mountAxes(angles, !!inverted);
  const vehicle = vehicleAxes(frame).map(axis => ({ ...axis, name: localizeMessage(axis.name) }));
  const title = tr("机体坐标系 · {0}", frame.toUpperCase());
  return <figure className="mount-diagram">
    <svg viewBox="-142 -116 284 232" role="img" aria-label={tr("{0}，{1}", title, vehicle.map(a => a.name).join(tr("，")))}>
      <g transform={`matrix(-.7071 -.4082 .7071 -.4082 0 0) rotate(${view * 90})`} stroke="#99adc4">
        {[-60, -30, 0, 30, 60].map(i => <path key={i} stroke="#dce5ef" strokeWidth="1.5"
          d={`M${i} -60 v120 M-60 ${i} h120`} />)}
        <path d="M-38 -38 L38 38 M-38 38 L38 -38" strokeWidth="9" />
        {[-38, 38].flatMap(x => [-38, 38].map(y =>
          <g key={`${x},${y}`} transform={`translate(${x},${y})`}>
            <circle r="21" fill="#e4ecf6" fillOpacity=".75" strokeWidth="1.8" />
            <circle r="6" fill="#93a9c1" />
          </g>))}
        <path d="M32 0 L14 17 H-20 L-26 10 V-10 L-20 -17 H14 Z" fill="#c4d3e5" strokeWidth="2" />
      </g>
      {vehicle.map(({ name, axis, length }) => {
        const [x, y] = project(axis, view, length);
        return <g key={name} fill="#354a65">
          <line x2={x} y2={y} stroke="#506581" strokeWidth="1.5" strokeDasharray="4 3" />
          <path transform={`translate(${x} ${y}) rotate(${Math.atan2(y, x) * 180 / Math.PI})`} d="M0 0 l-9 -4 v8 Z" />
          <text x={x} y={y + (y < 0 ? -10 : 17)} fontSize="13" fontWeight="600" textAnchor="middle">{name}</text>
        </g>;
      })}
      {axes && <>
        <Arrow point={project(axes.forward, view, 89)} color={lens} />
        {inverted != null && <Arrow point={project(axes.ports, view, 76)} color={edge} />}
      </>}
      <circle r="4" fill="#263c58" stroke="white" strokeWidth="1.5" />
    </svg>
    <figcaption>
      <div className="mount-title">
        <strong>{title}</strong>
        <button type="button" onClick={() => setView((view + 1) % 4)}>
          <Rotate3D size={14} />{tr("切换视角")}
        </button>
      </div>
      {axes ? <dl>
        <div><dt style={{ color: lens }}>{tr("双目朝向")}</dt><dd>{heading(tr, axes.forward)}</dd></div>
        {inverted != null && <div><dt style={{ color: edge }}>{tr("USB / SD 开口")}</dt><dd>{heading(tr, axes.ports)}</dd></div>}
      </dl> : <p>{tr("先选择双目朝向，再选择 USB 和 SD 卡槽所在的长边朝向。")}</p>}
      {axes && inverted != null && <StereoBoard forward={axes.forward} ports={axes.ports} />}
    </figcaption>
  </figure>;
}
