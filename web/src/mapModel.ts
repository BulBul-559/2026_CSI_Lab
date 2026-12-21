import type { Scene, Site, XYZ } from "./api";

export type MapSite = Site & { tint?: string };
export type MapLabel = {
  xyz_m: XYZ;
  text: string;
  color?: string;
  dot?: boolean;
};
export type MapStation = {
  station_id: string;
  ordinal: number;
  required: boolean;
  tx?: Site;
  rx: (Site & { role: string })[];
};
export const statuses = {
  unvisited: { title: "未采样", color: "var(--status-unvisited)" },
  running: { title: "执行中", color: "var(--status-running)" },
  pending: { title: "待审核", color: "var(--status-pending)" },
  accepted: { title: "已采样", color: "var(--status-accepted)" },
  retry: { title: "待复采", color: "var(--status-retry)" },
  skipped: { title: "已跳过", color: "var(--status-skipped)" },
} as const;

export type StationState = keyof typeof statuses;
export function statusTextColor(state: StationState) {
  if (state === "unvisited" || state === "skipped") return "var(--secondary)";
  return statuses[state].color;
}
export type Progress = Record<number, StationState>;
export type PlanCoverage = { required: number; completed: number };
export type PlanMap = {
  scene: Scene;
  tx: Site;
  stations: MapStation[];
  active: boolean;
  cursor: number;
  progress: Progress;
  coverage: PlanCoverage;
};
export const txColor = "var(--map-tx)";
export const focusColor = "var(--map-rx)";
export const routeColors = [focusColor, "var(--map-alt)"];
export function toSite(s: Site, text: string, color: string): MapLabel {
  return { xyz_m: s.xyz_m, text, color };
}

export function parseActual(site: Site, txt?: string) {
  const raw = txt?.trim();
  if (!raw) return site;
  const coordinates = raw.split(/[，,\s]+/).map(Number);
  if (coordinates.length !== 3 || !coordinates.every(Number.isFinite))
    return site;
  return { ...site, xyz_m: coordinates as XYZ };
}
