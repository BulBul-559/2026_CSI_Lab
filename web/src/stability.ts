import type { Report } from "./Quality.vue";

type Level = "stable" | "review" | "retake" | "insufficient";

export type Stability = {
  algorithm: "static-1";
  status: Level;
  reasons: string[];
  count: number;
  missing: number;
  rssi_span_db: number | null;
  phase_cells: number;
  checks: { label: string; status: Level; value: string }[];
  gain_span_db: number | null;
  shape_p95_db: number | null;
  drift_db: number | null;
  phase_p95_deg: number | null;
  weak_tones: number;
  tones: number;
  bad_cells: number;
  bad_packets: number;
  jumps: number;
  longest_run: number;
  worst: {
    packet: number;
    seq: number;
    k: number;
    delta_db: number;
    phase_deg: number | null;
  } | null;
  examples: number[];
};

export const labels = {
  stable: "合格",
  review: "提醒",
  retake: "警戒",
  insufficient: "评估不足",
};

export function groupLevel(reports: Report[]): Level {
  if (reports.some((r) => r.metrics.stability?.status === "retake"))
    return "retake";
  if (
    !reports.length ||
    reports.some(
      (r) =>
        !r.metrics.stability ||
        r.metrics.reason ||
        !r.metrics.correlation ||
        r.metrics.stability.status === "insufficient",
    )
  )
    return "insufficient";
  return reports.some((r) => r.metrics.stability?.status === "review")
    ? "review"
    : "stable";
}

export function checkLabel(reports: Report[]): string {
  const level = groupLevel(reports);
  if (!reports.length) return "暂无质检报告";
  if (level === "stable") return "合格 · 窗口稳定，建议保存";
  if (level === "insufficient" && reports.some((r) => !r.metrics.stability))
    return "旧报告 · 请重新质检或人工核对";
  const detail = reports.flatMap((r) => {
    const s = r.metrics.stability;
    if (s?.status !== level && !r.metrics.reason) return [];
    const reason = s?.reasons[0] || r.metrics.reason;
    return reason ? [r.role + " 路 " + reason] : [];
  });
  return [
    labels[level],
    level === "retake" ? "建议重采" : "请人工核对",
    ...detail,
  ].join(" · ");
}

// Keep the audit text short enough for Decision.evidence and readable in a queue.
export function observation(r: Report): string {
  const m = r.metrics;
  const receipt = [
    r.role,
    m.reason ||
      (!m.correlation ? "相关性不可用" : "P05 " + m.correlation.p05.toFixed(4)),
    "CRC " + (m.end?.crc_errors ?? "未知"),
    "丢弃 " + (m.end?.drops ?? "未知"),
  ];
  const s = m.stability;
  if (s) {
    receipt.push(
      labels[s.status],
      `异常 ${s.bad_packets}/${s.count} 包`,
      `突变 ${s.jumps} 次`,
    );
    if (s.status !== "stable" && s.reasons.length) receipt.push(s.reasons[0]);
  }
  return receipt.join(" · ").slice(0, 160);
}

export function metric(r: Report): string {
  const m = r.metrics;
  return m.reason ||
    !m.correlation ||
    m.stability?.status === "retake" ||
    m.stability?.status === "insufficient"
    ? ""
    : observation(r);
}

// The original seal covers the entire window and omits first/last. Re-evaluations
// store an explicit interval. A clean sub-window cannot vouch for the full group.
export function stableGroup(reports: Report[], target: number): boolean {
  return (
    target > 0 &&
    reports.length > 0 &&
    new Set(reports.map((r) => r.item_id)).size === reports.length &&
    new Set(reports.map((r) => r.role)).size === reports.length &&
    reports.every(
      ({ metrics: m }) =>
        m.stability?.algorithm === "static-1" &&
        m.stability.status === "stable" &&
        m.stability.missing === 0 &&
        m.stability.count === target &&
        m.count === target &&
        (m.first ?? 1) === 1 &&
        (m.last ?? m.count) === target &&
        !m.reason &&
        Number.isFinite(m.correlation?.p05) &&
        m.end?.end_reason === "complete" &&
        m.end.crc_errors === 0 &&
        m.end.drops === 0,
    )
  );
}
