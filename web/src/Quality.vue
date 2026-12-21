<script setup lang="ts">
import WindowContinuity, { type Continuity } from "./WindowContinuity.vue";
type Stats = { median: number; p05: number; std: number };
export type Report = {
  item_id: string;
  quality_id: string;
  role: string;
  metrics: {
    reason?: string;
    reference: number;
    first?: number;
    last?: number;
    count: number;
    correlation: Stats;
    curve: number[];
    rssi_dbm?: Stats;
    noise_dbm?: Stats;
    norm_db?: Stats;
    slope_deg?: Stats;
    span_us: number;
    max_gap_us: number;
    excluded: number;
    end?: { crc_errors: number; drops: number };
  };
};
defineProps<{
  reports: Report[];
  gaps: number;
  continuity?: Continuity | null;
}>();
function points(values: number[]) {
  const floor = Math.min(0.99, ...values);
  return values
    .map((n, i) =>
      [
        (i * 320) / (values.length - 1),
        42 - (40 * (n - floor)) / (1 - floor),
      ].join(","),
    )
    .join(" ");
}
const show = (v?: number) => (v == null ? "未知" : v.toFixed(2));
</script>
<template>
  <div>
    <div class="line">
      <strong>原始频响稳定性</strong
      ><small>未校准 · 全组有效序号并集缺口 {{ gaps }}</small>
    </div>
    <WindowContinuity :summary="continuity" detail />
    <small v-if="continuity"
      >只统计正式窗口首尾之间的有效包。全组并集包含未配对和冗余数据。</small
    >
    <div class="qualityGrid">
      <article v-for="{ metrics: m, role } in reports">
        <b>{{ role }} 路</b>
        <span v-if="m.reason">不可评估 · {{ m.reason }}</span>
        <template v-else>
          <strong>{{ m.correlation.median.toFixed(4) }}</strong> 中位数　P05
          {{ m.correlation.p05.toFixed(4) }}
          <svg
            viewBox="0 0 320 44"
            preserveAspectRatio="none"
            role="img"
            :aria-label="role + ' 路逐包复相关幅值'"
          >
            <path
              d="M0 2H320 M0 22H320 M0 42H320"
              stroke="var(--line)"
              fill="none"
            />
            <polyline
              :points="points(m.curve)"
              fill="none"
              stroke="var(--signal-correlation)"
              stroke-width="1.7"
              vector-effect="non-scaling-stroke"
            />
          </svg>
          <small
            >第 {{ m.first ?? 1 }}–{{ m.last ?? m.count }} 包 · 参考 #{{
              m.reference
            }}
            · 纵轴 {{ Math.min(0.99, ...m.curve).toFixed(4) }}–1</small
          >
        </template>
        <p>
          跨度 {{ show(m.span_us / 1000) }} ms　最大间隔
          {{ show(m.max_gap_us == null ? undefined : m.max_gap_us / 1000) }} ms
        </p>
        <p>
          幅度 σ {{ show(m.norm_db?.std) }} dB　斜率 σ
          {{ show(m.slope_deg?.std) }}° / 子载波
        </p>
        <p>
          RSSI {{ show(m.rssi_dbm?.median) }} dBm　噪声底
          {{ show(m.noise_dbm?.median) }} dBm
        </p>
        <p>
          排除 {{ m.excluded }} 包　CRC 错误
          {{ m.end?.crc_errors ?? "未知" }}　板端丢弃计数
          {{ m.end?.drops ?? "未知" }}
        </p>
      </article>
    </div>
    <small
      >复相关幅值对整体旋转、缩放不敏感。逐路独立绘制，未设置自动拒收阈值。</small
    >
  </div>
</template>
<style scoped>
.qualityGrid {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(320px, 100%), 1fr));
  gap: 12px;
  margin: 9px 0;
}
article {
  min-width: 0;
  border-radius: 9px;
  padding: 12px 15px;
  background: var(--soft);
  font-size: 13px;
}
b {
  margin-right: 12px;
}
strong {
  font-variant-numeric: tabular-nums;
  color: var(--accent);
}
svg {
  display: block;
  height: 54px;
  width: 100%;
  margin-top: 7px;
}
p {
  font-size: 12px;
  margin-top: 3px;
}
</style>
