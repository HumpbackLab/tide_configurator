export type Direction = [number, number, number];
export type OutputFrame = "frd" | "flu";

// Draw both conventions on the same physical airframe, using FRD for the projection.
export function vehicleAxes(frame: OutputFrame) {
  const sign = frame === "frd" ? 1 : -1;
  return [
    { name: "X 机头", axis: [1, 0, 0], length: 142 },
    { name: sign === 1 ? "Y 右" : "Y 左", axis: [0, sign, 0], length: 142 },
    { name: sign === 1 ? "Z 下" : "Z 上", axis: [0, 0, sign], length: 108 },
  ] satisfies { name: string; axis: Direction; length: number }[];
}

// Camera FRD to vehicle FRD. Match PoseConfig's Rz(yaw) Ry(pitch) Rx(roll).
export function mountAxes(angles: (number | "")[], inverted = false) {
  if (angles.length !== 3 || angles.some(a => a === "" || !Number.isFinite(a) || Math.abs(a) > 180)) return null;
  const [r, p, y] = angles.map(a => Number(a) * Math.PI / 180);
  const [cr, cp, cy] = [r, p, y].map(Math.cos);
  const [sr, sp, sy] = [r, p, y].map(Math.sin);
  const forward: Direction = [cy * cp, sy * cp, -sp];
  // The top of the image is the negative camera Z axis.
  const up: Direction = [-cy * sp * cr - sy * sr, -sy * sp * cr + cy * sr, -cp * cr];
  // The USB and SD openings stay on the same physical edge when the image flips.
  const ports: Direction = inverted ? [-up[0], -up[1], -up[2]] : up;
  return { forward, up, ports };
}

// Use yaw = 0 for vertical views. The four roll choices cover the remaining axis.
export const views = [
  { name: "机头", pitch: 0, yaw: 0 },
  { name: "机尾", pitch: 0, yaw: 180 },
  { name: "左侧", pitch: 0, yaw: -90 },
  { name: "右侧", pitch: 0, yaw: 90 },
  { name: "上方", pitch: 90, yaw: 0 },
  { name: "下方", pitch: -90, yaw: 0 },
];

const directions = views.map(({ pitch, yaw }) => mountAxes([0, pitch, yaw])!.forward);

export function directionName(axis: Direction) {
  const index = directions.findIndex(d => d.every((v, i) => Math.abs(v - axis[i]) < 1e-8));
  return views[index]?.name ?? "";
}

export function mountChoices(facing: string, inverted: boolean) {
  const view = views.find(v => v.name === facing);
  if (!view) return [];
  return [0, 90, 180, -90].map(turn => {
    const roll = inverted ? (turn > 0 ? turn - 180 : turn + 180) : turn;
    const angles = [roll, view.pitch, view.yaw];
    return { name: directionName(mountAxes(angles, inverted)!.ports), angles };
  });
}

// Look at the lens face. Screen up is vehicle up projected onto the PCB,
// or the nose for a vertical view. Screen right is screen up × lens direction.
export function boardView([x, y, z]: Direction, [px, py, pz]: Direction) {
  const vertical = Math.hypot(x, y) < 1e-8;
  const angle = vertical ? Math.atan2(-z * py, px) : Math.atan2(y * px - x * py, -pz);
  return { rotation: angle * 180 / Math.PI, vertical };
}
