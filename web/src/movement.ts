import type { XYZ } from "./api";

export type Target = {
  device_id: string;
  label?: string;
  physical_id?: string | null;
  role: string;
  code: string;
  xyz_m: XYZ;
  orientation?: unknown;
  reference?: string;
  measured?: boolean;
};
export type Origin = {
  id: string;
  scope: string;
  ordinal: number;
  day: string;
  points: Target[];
};
export function origin(
  id: string,
  scope: string,
  ordinal: number,
  points: Target[],
  actual: Record<string, XYZ | undefined>,
): Origin {
  return {
    id,
    scope,
    ordinal,
    day: new Date().toDateString(),
    points: points.map((p) => ({
      ...p,
      xyz_m: [...(actual[p.role] || p.xyz_m)] as XYZ,
      measured: !!actual[p.role],
    })),
  };
}
function fixed(n: number) {
  return Math.abs(n).toFixed(2);
}
function distance(n: number) {
  return Math.abs(n) < 0.005 ? "不足 0.01" : fixed(n);
}
function axis(n: number, pos: string, neg: string) {
  return n === 0 ? "" : (n > 0 ? pos : neg) + " " + distance(n) + " m";
}
function orientation(value: unknown) {
  if (!value || typeof value !== "object" || Array.isArray(value)) return;
  const axes = Object.entries(value).sort(([a], [b]) => a.localeCompare(b));
  if (
    !axes.length ||
    axes.some(
      ([, v]) =>
        !Array.isArray(v) || v.length !== 3 || !v.every(Number.isFinite),
    )
  )
    return;
  return {
    key: JSON.stringify(axes),
    text: axes.map(([name, v]) => name + " (" + v.join(", ") + ")").join(" · "),
  };
}
export function movement(points: Target[], previous?: Origin) {
  return points
    .map((p) => {
      const before = previous?.points.find(
        (v) =>
          !!p.device_id &&
          v.device_id === p.device_id &&
          (p.physical_id || null) === (v.physical_id || null) &&
          p.reference === v.reference,
      );
      const from = orientation(before?.orientation),
        to = orientation(p.orientation);
      const rotated = !!from && !!to && from.key !== to.key;
      const heading =
        !from || !to ? "请核对朝向" : rotated ? "朝向有变，请核对" : "朝向不变";
      const [dx, dy, dz] = p.xyz_m.map((n, i) => {
        const delta = before ? n - before.xyz_m[i] : 0;
        return Math.abs(delta) < 1e-9 ? 0 : delta;
      });
      const steps = [axis(dx, "向北", "向南"), axis(dy, "向东", "向西")].filter(
        Boolean,
      );
      const z =
        axis(dz, "升高", "降低") || "高度保持 " + p.xyz_m[2].toFixed(2) + " m";
      const text = !before
        ? "按目标坐标摆位"
        : steps.length
          ? steps.join(" · ")
          : dz
            ? "水平位置不变"
            : rotated
              ? "原地调整朝向"
              : "位置不变";
      return {
        p,
        text,
        note: before ? z + " · " + heading : "请核对高度及朝向",
        moving:
          !!before && !!(dx || dy || dz || rotated || before.role !== p.role),
        fromDirection: rotated ? from.text : undefined,
        targetDirection: to?.text,
        before,
        dx,
        dy,
        steps,
      };
    })
    .sort((a, b) => Number(b.moving) - Number(a.moving));
}
