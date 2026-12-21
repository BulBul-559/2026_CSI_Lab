import type { Site } from "./api";

export function pointCode(prefix: string, number: number) {
  return prefix.trim() + String(number).padStart(3, "0");
}

export function pathLength(sites: Site[]) {
  let total = 0;
  for (let i = 1; i < sites.length; i++) {
    const [x, y, z] = sites[i].xyz_m;
    const [a, b, c] = sites[i - 1].xyz_m;
    total += Math.hypot(x - a, y - b, z - c);
  }
  return total;
}

// A nearest-neighbour walk can get trapped inside a grid. Also try two
// serpentine sweeps, favouring them on a tie and keeping the same start.
function sweep(sites: Site[], values: number[][], axis: number) {
  const row = 1 - axis;
  const indices = values
    .map((_, i) => i)
    .sort((i, j) => {
      const a = values[i],
        b = values[j];
      return a[2] - b[2] || a[row] - b[row] || a[axis] - b[axis];
    });
  const result: Site[] = [];
  let reverse = false;
  for (let i = 0; i < indices.length;) {
    const a = values[indices[i]];
    let end = i + 1;
    while (end < indices.length) {
      const b = values[indices[end]];
      if (a[row] !== b[row] || a[2] !== b[2]) break;
      end++;
    }
    for (let k = i; k < end; k++)
      result.push(sites[indices[reverse ? end - 1 - (k - i) : k]]);
    i = end;
    reverse = !reverse;
  }
  return result;
}

// Walk from the origin to the nearest available point. On a tie, favour
// continuing in the same direction, then use coordinate order.
// Scan outwards along the widest axis; once the axial separation alone is
// too large no farther candidate on that side can be nearer in 3D.
export function spatialOrder(sites: Site[]): Site[] {
  if (!sites.length) return [];
  const values = sites.map((p) => [...p.xyz_m]);
  if (values.some((v) => !v.every(Number.isFinite)))
    throw Error("请先补齐点位坐标");
  const spans = [0, 1, 2].map((axis) => {
    const coords = values.map((p) => p[axis]);
    return Math.max(...coords) - Math.min(...coords);
  });
  const axis = spans.indexOf(Math.max(...spans));
  const remaining = values
    .map((p, i) => ({ x: p[0], y: p[1], z: p[2], i, key: p[axis] }))
    .sort((a, b) => a.key - b.key || a.z - b.z || a.y - b.y || a.x - b.x);
  const result: Site[] = [];
  let x = 0,
    y = 0,
    z = 0,
    dx = 0,
    dy = 0,
    dz = 0,
    key = 0;
  let split = remaining.findIndex((p) => p.key >= key);
  if (split === -1) split = remaining.length;
  while (remaining.length) {
    let best = -1,
      min = Infinity,
      forward = -Infinity;
    for (const direction of [1, -1]) {
      for (
        let i = direction === 1 ? split : split - 1;
        i >= 0 && i < remaining.length;
        i += direction
      ) {
        const p = remaining[i];
        const tolerance = min * 1e-10;
        if ((p.key - key) ** 2 > min + tolerance) break;
        const a = p.x - x,
          b = p.y - y,
          c = p.z - z;
        const d = a * a + b * b + c * c;
        if (d > min + tolerance) continue;
        const projection = dx * a + dy * b + dz * c;
        if (Math.abs(d - min) <= tolerance && best !== -1) {
          if (projection < forward || (projection === forward && i > best))
            continue;
        }
        best = i;
        min = d;
        forward = projection;
      }
    }
    const [next] = remaining.splice(best, 1);
    split = best;
    dx = next.x - x;
    dy = next.y - y;
    dz = next.z - z;
    x = next.x;
    y = next.y;
    z = next.z;
    key = next.key;
    result.push(sites[next.i]);
  }
  let route = result;
  let length = pathLength(route);
  for (const axis of [1, 0]) {
    const candidate = sweep(sites, values, axis);
    if (candidate[0] !== result[0]) continue;
    const d = pathLength(candidate);
    if (d <= length) {
      length = d;
      route = candidate;
    }
  }
  return route;
}

// Only the selected slots move. The actual order is persisted separately
// from the code, so P999 still precedes P1000 and mixed prefixes are safe.
export function renumber(
  all: Site[],
  route: Site[],
  prefix: string,
  start: number,
) {
  if (!prefix.trim() || prefix.trim().length > 150)
    throw Error("请填写 1 至 150 个字符的前缀");
  if (
    !Number.isSafeInteger(start) ||
    start < 0 ||
    start + route.length - 1 > 999999999
  )
    throw Error("请输入非负整数，结束编号不能超过 999999999");
  const selected = new Set(route);
  if (
    !route.length ||
    selected.size !== route.length ||
    all.filter((p) => selected.has(p)).length !== route.length
  )
    throw Error("所选点位已变化，请重新选择");
  const reserved = new Set(
    all.filter((p) => !selected.has(p)).map((p) => p.code.trim()),
  );
  let n = 0;
  return all.map((p) => {
    if (!selected.has(p)) return p;
    const code = pointCode(prefix, start + n);
    if (reserved.has(code))
      throw Error(code + " 与未选点重名，请修改前缀或起始号");
    return { ...route[n++], code };
  });
}
