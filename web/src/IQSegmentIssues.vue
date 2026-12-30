<script lang="ts">
export type SegmentEvidence = {
  round_no: number;
  error?: string | null;
  metadata?: {
    byte_count?: number;
    sample_count?: number;
    expected_pairs?: number;
  };
};
export type CaptureRecovery = {
  recovery?: string;
  iqb1?: { released?: boolean; identity_confirmed?: boolean }[];
};

// REC and IQB1 may use the same short S31 profile. The plan alone cannot
// identify the readout selected by the trusted deployment.
export function s31Readout(readout?: string | null, profile?: string) {
  const short = profile === "s31-iq8-20m-179456";
  if (readout === "iqb1") {
    const window = short
      ? " · 短窗 179,456 对"
      : profile === "s31-iq8-20m-8257536"
        ? " · 长窗 8,257,536 对"
        : "";
    return "S31 IQB1 分块回读试验" + window;
  }
  return short && (!readout || readout === "standard")
    ? "S31 常规串口回读 · 短窗 179,456 对"
    : "";
}

// IQB1 writes each round before freeing its cache. Earlier released rounds
// can still be previewed when a later round stops. The Hub rechecks the proof.
export function hasReadoutReceipt(
  s: SegmentEvidence,
  readout?: string | null,
  recovery?: CaptureRecovery,
) {
  if (readout !== "iqb1") return true;
  const proof = recovery?.iqb1?.[s.round_no - 1];
  return proof?.released === true && proof.identity_confirmed === true;
}
</script>

<script setup lang="ts">
import { computed } from "vue";
const props = defineProps<{
  segments?: SegmentEvidence[];
  readout?: string | null;
  recovery?: CaptureRecovery;
  state: string;
}>();
const issues = computed(
  () =>
    props.segments?.filter(
      (s) => s.error || !hasReadoutReceipt(s, props.readout, props.recovery),
    ) || [],
);
function quantity(n: number | undefined): n is number {
  return n !== undefined && Number.isSafeInteger(n) && n >= 0;
}
function counts(meta: SegmentEvidence["metadata"]) {
  const received = meta?.byte_count;
  const expected = meta?.expected_pairs;
  if (!quantity(expected)) return "";
  if (!quantity(received))
    return quantity(meta?.sample_count)
      ? `实收 ${meta.sample_count} / ${expected} 对。`
      : "";
  const delta = 2 * expected - received;
  const difference =
    delta === 0
      ? ""
      : `，${delta > 0 ? "缺" : "多"} ${Math.abs(delta).toLocaleString("zh-CN")} 字节`;
  const odd = received % 2 ? "有 1 字节无法配成 I/Q 对。" : "";
  return `实收 ${received.toLocaleString("zh-CN")} / ${(2 * expected).toLocaleString("zh-CN")} 字节${difference}。${odd}`;
}
</script>

<template>
  <template v-if="!['queued', 'recording', 'stopping'].includes(state)">
    <p v-for="s in issues" :key="s.round_no" role="alert">
      第 {{ s.round_no }} 轮{{
        s.error ? "未通过完整性校验" : "缓存释放或板卡身份待核对"
      }}
      · {{ counts(s.metadata) }}此段不可回放。{{ s.error || "" }}
    </p>
    <p
      v-if="readout !== 'iqw1' && recovery?.recovery === 'isolated'"
      class="notice"
    >
      板卡恢复未确认，请核对接收板当前应用和缓存状态后再采集。
    </p>
  </template>
</template>
