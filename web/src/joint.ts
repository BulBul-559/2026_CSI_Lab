import type { Task } from "./planning";
import { api, type XYZ } from "./api";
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
  leg?: string;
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
  return v.setup.points.map((p) => sceneRole(p.role) + " " + p.code).join("　");
}

export function sceneRole(role: string) {
  return role.toLowerCase() === "tx" ? "BS" : "UE " + role;
}
export function legLabel(leg = "DL") {
  return leg === "DL" ? "下行 DL" : "上行 UL · UE " + leg.slice(3);
}

// A station may need several recordings. Always create their ordered queue
// through the same preview hash check as the full multi-task planner.
export async function openFieldQueue(
  jobId: string,
  taskId: string,
  stationId?: string,
  advance = false,
  gapsOnly = !stationId,
) {
  const root = "jobs/" + jobId + "/queues";
  const scope = {
    task_ids: [taskId],
    station_ids: stationId ? [stationId] : undefined,
    order: "task",
    review: "each",
    gaps_only: gapsOnly,
  };
  const preview = await api<Preview>(root + "/preview", scope);
  if (!preview.groups)
    throw Error("没有可执行的组。请先核对待审记录和站次状态。");
  const result = await api(root, { scope, preview_hash: preview.preview_hash });
  try {
    localStorage.setItem(
      "csi.queue." + result.queue_id,
      JSON.stringify({ advance, onlyNew: gapsOnly }),
    );
  } catch {
    /* Local preferences may be disabled. */
  }
  const to = "#queue/" + result.queue_id;
  const from = location.hash;
  try {
    sessionStorage.setItem("field-origin", JSON.stringify({ from, to }));
  } catch {
    /* Opening the field is still possible without return history. */
  }
  location.hash = to;
}
