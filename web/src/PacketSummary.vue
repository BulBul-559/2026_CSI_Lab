<script setup lang="ts">
import { computed } from "vue";
import type { SealedCounts } from "./captureCounts";

const props = defineProps<{ stats: SealedCounts }>();
const unit = computed(() => (props.stats.paired ? "对" : "包"));
</script>

<template>
  <div class="packet-summary" aria-label="录制包数" role="group">
    <span
      >目标 <b>{{ stats.target }} {{ unit }}</b></span
    >
    <span
      >{{ stats.paired ? "已配对" : "实收" }}
      <b>{{ stats.received }} {{ unit }}</b></span
    >
    <template v-if="stats.selected !== null">
      <span class="selected"
        >正式选取 <b>{{ stats.selected }} {{ unit }}</b></span
      >
      <span
        >冗余 <b>{{ stats.extra }} {{ unit }}</b></span
      >
    </template>
    <span v-else class="incomplete">未形成完整窗口</span>
  </div>
</template>

<style scoped>
.packet-summary {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 8px 18px;
  font-size: 14px;
  font-variant-numeric: tabular-nums;
  color: var(--secondary);
}
span {
  white-space: nowrap;
}
b {
  color: var(--ink);
}
.selected,
.selected b {
  color: var(--accent);
}
.incomplete {
  color: var(--warm);
}
@media (max-width: 650px) {
  .packet-summary {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(min(126px, 100%), 1fr));
    gap: 6px 8px;
  }
}
</style>
