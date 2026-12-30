<script lang="ts">
// IQW1 archives bytes before releasing the frozen buffer and switching
// back to CSI. A segment alone is never sufficient for playback.
export function wirelessPending(
  readout: string | null | undefined,
  state: string,
) {
  if (
    readout !== "iqw1" ||
    ["pending_review", "accepted", "rejected"].includes(state)
  )
    return "";
  return ["queued", "recording", "stopping"].includes(state)
    ? "无线流程进行中"
    : "无线流程未完成";
}
export type WirelessRecovery = {
  iqw1?: { released?: boolean; wire?: { release_ack?: boolean } }[];
};
</script>

<script setup lang="ts">
import { computed } from "vue";
const props = defineProps<{
  state: string;
  segments?: { metadata?: { byte_count?: number } }[];
  recovery?: WirelessRecovery;
}>();
const bytes = computed(() => {
  let total = 0;
  for (const s of props.segments || []) {
    const n = s.metadata?.byte_count;
    if (n === undefined || !Number.isSafeInteger(n) || n < 0) return;
    total += n;
  }
  return total;
});
const released = computed(() => {
  const proofs = props.recovery?.iqw1;
  return (
    proofs?.length === 1 &&
    proofs[0]?.released === true &&
    proofs[0]?.wire?.release_ack === true
  );
});
</script>

<template>
  <section aria-label="无线归档证据" class="notice">
    <strong v-if="bytes === undefined">归档字节数未知</strong>
    <strong v-else-if="bytes"
      >已保全 {{ bytes.toLocaleString("zh-CN") }} 字节</strong
    >
    <strong v-else>尚无已归档的采样字节</strong>
    <span v-if="['queued', 'recording', 'stopping'].includes(state)">
      · 请等待无线流程结束后再查看波形。
    </span>
    <span v-else>
      · {{ released ? "已收到缓存释放回执" : "缓存释放待核对" }}，CSI
      恢复待核对。此组暂不可回放、审核或导出。请先核对接收板状态。
    </span>
  </section>
</template>
