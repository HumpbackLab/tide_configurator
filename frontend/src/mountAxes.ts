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
export function mountAxes(angles: (number | "")[]) {
  if (angles.length !== 3 || angles.some(a => a === "" || !Number.isFinite(a) || Math.abs(a) > 180)) return null;
  const [r, p, y] = angles.map(a => Number(a) * Math.PI / 180);
  const [cr, cp, cy] = [r, p, y].map(Math.cos);
  const [sr, sp, sy] = [r, p, y].map(Math.sin);
  const forward: Direction = [cy * cp, sy * cp, -sp];
  // The top of the image is the negative camera Z axis.
  const up: Direction = [-cy * sp * cr - sy * sr, -sy * sp * cr + cy * sr, -cp * cr];
  return { forward, up };
}
