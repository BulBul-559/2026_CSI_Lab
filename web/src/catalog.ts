import type { Task } from "./planning";
export const labels = {
  projects: "项目",
  jobs: "Job",
  tasks: "Task",
  packages: "Package",
  items: "Item",
} as const;
export type CatalogMode = keyof typeof labels;
export const levels = Object.keys(labels) as CatalogMode[];
export type CatalogRow = {
  id: string;
  version: number;
  project_id: string;
  project_name: string;
  place: string;
  owner: string;
  description: string;
  note: string;
  archived?: number;
  name?: string;
  job_count: number;
  task_count: number;
  package_count: number;
  item_count: number;
  scene_version_id: string;
  scene_revision: number;
  job_id: string;
  job_name: string;
  layout_locked: number;
  task_id: string;
  task_name: string;
  tx_code: string;
  radio: Task["radio"];
  capture: Task["capture"];
  active_plan_version_id: string | null;
  status: string;
  station_id: string;
  ordinal: number;
  package_id: string;
  matched: number;
  target_count: number;
  triggered_at: number;
  device_label: string;
  location_code: string;
  role: string;
  record_count: number;
  valid_count: number | null;
  unmatched_count: number | null;
};
export type Impact = {
  token: string;
  blocked: string | null;
  counts: Record<string, number>;
};
export const affected: Record<string, string> = {
  projects: "个项目",
  jobs: "个 Job",
  tx_points: "个发射点",
  rx_points: "个接收点",
  tasks: "个 Task",
  stations: "站",
  packages: "个 Package",
  items: "个 Item",
  datasets: "份数据集草稿",
  releases: "个发布版本及其 H5",
};
export const statuses: Record<string, string> = {
  collecting: "采集中",
  pending_review: "待复核",
  accepted: "已保留",
  rejected: "已拒收",
  incomplete: "未收全",
};
export function titleFor(k: CatalogMode, r: CatalogRow): string {
  if (k === "projects") return r.project_name;
  if (k === "jobs") return r.job_name;
  if (k === "tasks")
    return (
      r.task_name ||
      (r.radio
        ? r.tx_code + " · CH " + r.radio.channel + " · " + r.radio.phy
        : r.tx_code || r.id)
    );
  return k === "packages"
    ? "第 " + r.ordinal + " 站 · " + (r.package_id || r.id || "").slice(-8)
    : r.device_label + " · " + r.location_code;
}
