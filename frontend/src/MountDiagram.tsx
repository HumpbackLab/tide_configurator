import { Rotate3D } from "lucide-react";
import { useState } from "react";
import { mountAxes, vehicleAxes, type Direction, type OutputFrame } from "./mountAxes";

const lens = "#0f62fe";
const top = "#b65000";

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

function heading([x, y, z]: Direction) {
  const names = [[x, "机头", "机尾"], [y, "右侧", "左侧"], [z, "下方", "上方"]] as const;
  return names.filter(([v]) => Math.abs(v) > 1e-8).map(([v, pos, neg]) => v > 0 ? pos : neg).join(" · ");
}

export function MountDiagram({ angles, frame }: { angles: (number | "")[]; frame: OutputFrame }) {
  const [view, setView] = useState(0);
  const axes = mountAxes(angles);
  const vehicle = vehicleAxes(frame);
  const title = `机体坐标系 · ${frame.toUpperCase()}`;
  return <figure className="mount-diagram">
    <svg viewBox="-142 -116 284 232" role="img" aria-label={`${title}，${vehicle.map(a => a.name).join("，")}`}>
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
        <Arrow point={project(axes.up, view, 76)} color={top} />
      </>}
      <circle r="4" fill="#263c58" stroke="white" strokeWidth="1.5" />
    </svg>
    <figcaption>
      <strong>{title}</strong>
      {axes ? <dl>
        <div><dt style={{ color: lens }}>双目朝向</dt><dd>{heading(axes.forward)}</dd></div>
        <div><dt style={{ color: top }}>图像上方</dt><dd>{heading(axes.up)}</dd></div>
      </dl> : <p>选择安装预设或填入三个有效角度，预览双目朝向和图像上方。</p>}
      <button type="button" onClick={() => setView((view + 1) % 4)}>
        <Rotate3D size={14} />切换视角
      </button>
    </figcaption>
  </figure>;
}
