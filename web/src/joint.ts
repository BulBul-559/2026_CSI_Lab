import type { Task } from "./planning";
import type { XYZ } from "./api";
export type Point = {
  point_id: string;
  device_id: string;
  physical_id: string | null;
  role: string;
  code: string;
  label: string;
  reference: string;
  xyz_m: XYZ;
  movement: string;
  orientation: Record<string, XYZ> | null;
};
export type Line = {
  task_id: string;
  station_id: string;
  station_no: number;
  line_id: string;
  state: string;
  attempts: number;
  package_id: string | null;
  package_version: number | null;
  session_id: string | null;
  run_id: string | null;
  run_state: string | null;
  matched: number | null;
  failure: string | null;
};
export type Visit = {
  visit_id: string;
  ordinal: number;
  move: string[];
  setup: {
    points: Point[];
    unknown: boolean;
    install: Record<string, unknown>;
  };
  lines: Line[];
};
export type Route = {
  plans: Record<string, Task>;
  groups: number;
  visits: Visit[];
};
export type Preview = Route & {
  preview_hash: string;
  distance_m: number;
  switches: number;
  issues: Record<string, string[]>;
  excluded: Record<string, number>;
};
export type Queue = Route & {
  queue_id: string;
  job_id: string;
  job_name: string;
  version: number;
  state: string;
  accepted: number;
  pending: number;
  fault: string | null;
  review: "each" | "visit";
  held: boolean;
  active_visit: string | null;
  next_visit_id: string | null;
  lease_until: number | null;
  stop_requested: number;
  scope: { setup_note: string | null };
};
export type Summary = {
  queue_id: string;
  updated_at: number;
  state: string;
  groups: number;
  visits: number;
  accepted: number;
  review: string;
};
export const titles: Record<string, string> = {
  planned: "待开始",
  running: "执行中",
  review: "待复核",
  paused: "已暂停",
  completed: "已完成",
  faulted: "需要处理",
  waiting: "未开始",
  connecting: "连接设备",
  recording: "录制中",
  accepted: "已通过",
  failed: "未完成",
  interrupted: "已中断",
  cancelled: "已中止",
  rejected: "待复采",
  arming: "准备接收",
  settling: "静置中",
  draining: "回传中",
  finalizing: "正在封存",
  pending: "待复核",
  skipped: "跳过",
  active: "进行中",
  optional: "非必采",
};
export function radio(t: Task) {
  return "CH " + t.radio.channel + " · " + t.radio.phy;
}
export function label(v: Visit) {
  return v.setup.points.map((p) => p.role + " " + p.code).join("　");
}
