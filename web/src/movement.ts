import type { XYZ } from "./api";

export type Target = {
  device_id: string;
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
function sameOrientation(a: unknown, b: unknown) {
  if (!a || !b) return "请核对朝向";
  const normal = (o: object) =>
    JSON.stringify(Object.entries(o).sort(([k], [l]) => k.localeCompare(l)));
  return normal(a) === normal(b) ? "朝向不变" : "朝向有变，请核对";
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
      if (!before)
        return {
          p,
          text: "按目标坐标摆位",
          note: "请核对高度及朝向",
          before,
          dx: 0,
          dy: 0,
          steps: [] as string[],
        };
      const [dx, dy, dz] = p.xyz_m.map((n, i) => {
        const delta = n - before.xyz_m[i];
        return Math.abs(delta) < 1e-9 ? 0 : delta;
      });
      const steps = [axis(dx, "向北", "向南"), axis(dy, "向东", "向西")].filter(
        Boolean,
      );
      const z =
        axis(dz, "升高", "降低") || "高度保持 " + p.xyz_m[2].toFixed(2) + " m";
      const text = steps.length
        ? steps.join(" · ")
        : dz
          ? "水平位置不变"
          : "位置不变";
      return {
        p,
        text,
        note: z + " · " + sameOrientation(before.orientation, p.orientation),
        before,
        dx,
        dy,
        steps,
      };
    })
    .sort((a, b) => Number(!!b.steps.length) - Number(!!a.steps.length));
}
