import type { Site } from "./api";
export type Device = {
  device_id: string;
  firmware_id: number;
  label: string;
  model: string;
};
export type Link = {
  role: string;
  device_id: string;
  path: string;
  movement: string;
  purpose: string;
};
export type Setup = { tx_device_id: string; tx_path: string; rx: Link[] };
export type Direction = "DL" | "UL" | "BOTH";
export type Radio = {
  channel: number;
  mode_id: number;
  period_us: number;
  ltf: string;
};
export type Mode = Radio & { phy: string; bandwidth_hz: number };
export type Capabilities = {
  modes: Mode[];
  count_limit: number;
  cache_limit: number;
};
export type Job = {
  kind?: "csi" | "iq";
  job_id: string;
  independent_layout: number;
  layout_locked: number;
  scene_version_id: string;
  name: string;
  version: number;
  scope: {
    source?: "listen" | "scheduled";
    direction?: Direction;
    tx_site_ids: string[];
    radio_options: Radio[];
    device_sets: Setup[];
    required_combinations?: string[];
    exceptions?: Record<string, string>;
  };
};
export type Task = {
  name: string;
  task_id: string;
  version: number;
  active_plan_version_id: string | null;
  tx_site_id: string;
  radio: Mode & Setup & { direction?: Direction };
  capture: { target_count: number; settle_ms: number };
  combination: string;
};
export type Plan = {
  state: string;
  revision_no: number;
  plan_version_id: string;
  base_plan_version_id: string | null;
  preview_hash: string;
  reason: string;
};
export type Stop = {
  ordinal: number;
  station_id: string;
  version: number;
  required: boolean;
  skip_reason: string | null;
  instruction: string;
  rx: (Site & {
    role: string;
    orientation: unknown;
    default_orientation?: unknown;
  })[];
};
export type Choice = {
  combination: string;
  created: boolean;
  selected: boolean;
  required: boolean;
  error: null | {
    message: string;
    details?: { roles?: string[]; limit?: number; row?: number };
  };
};
export type Estimate = {
  matrix: Choice[];
  tasks: number;
  stations: number;
  packages: number;
  items: number;
  events: number;
  tx_us: number;
  settle_ms: number;
  preview_hash: string;
  missing_required: string[];
};

// The plan retains the original point keys. Only the execution legs are
// transmitters and receivers. Older jobs have no direction and run downlink.
export const directionNames = {
  DL: "下行 DL",
  UL: "上行 UL",
  BOTH: "双向 DL + UL",
};
export function directionName(direction: Direction = "DL") {
  return directionNames[direction];
}

export function legs(set: Setup, direction: Direction = "DL") {
  const result = [];
  if (direction !== "UL")
    result.push({
      label: "BS → " + set.rx.map((r) => "UE " + r.role).join(" + "),
      tx_device_id: set.tx_device_id,
      rx: set.rx,
    });
  if (direction !== "DL")
    for (const r of set.rx) {
      result.push({
        label: "UE " + r.role + " → BS",
        tx_device_id: r.device_id,
        rx: [{ device_id: set.tx_device_id }],
      });
    }
  return result;
}

export function compatible(
  devices: Device[],
  role: "BS" | "UE",
  direction: Direction = "DL",
) {
  const transmitsOnly = role === "BS" ? direction === "DL" : direction === "UL";
  return devices.filter((d) => transmitsOnly || d.model === "C5");
}
