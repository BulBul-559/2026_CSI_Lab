<script setup lang="ts">
import { computed } from "vue";
import { Activity, TriangleAlert } from "lucide-vue-next";

export type Continuity = {
  selected: number;
  first_seq: number;
  last_seq: number;
  missing: number;
  jumps: number;
  missing_only: Record<string, number>;
  missing_all: number;
  max_gap_us: number;
};
const props = defineProps<{
  summary?: Continuity | null;
  detail?: boolean;
}>();
const roles = computed(() => Object.entries(props.summary?.missing_only ?? {}));
</script>
<template>
  <div
    v-if="summary"
    class="continuity"
    :class="{ interrupted: summary.missing }"
  >
    <strong>
      <TriangleAlert v-if="summary.missing" :size="15" aria-hidden="true" />
      <Activity v-else :size="15" aria-hidden="true" />
      正式窗口 {{ summary.selected }} {{ roles.length > 1 ? "对" : "包" }} ·
      <template v-if="summary.missing"
        >缺 {{ summary.missing }} 个序号</template
      >
      <template v-else>序号连续</template>
    </strong>
    <span v-if="summary.missing && roles.length === 2">
      <span v-for="[role, n] in roles" :key="role"
        >仅 {{ role }} 缺 {{ n }}</span
      >
      <span>两路均缺 {{ summary.missing_all }}</span>
    </span>
    <span v-if="detail || summary.missing">
      <span v-if="detail"
        >序号 {{ summary.first_seq }} → {{ summary.last_seq }}</span
      >
      <span v-if="summary.jumps">跳号 {{ summary.jumps }} 次</span>
      <span>最大间隔 {{ summary.max_gap_us / 1000 }} ms</span>
    </span>
  </div>
  <small v-else-if="detail">正式窗口序号连续性未知</small>
</template>
<style scoped>
.continuity {
  display: grid;
  gap: 4px;
  font-size: 0.82rem;
  font-variant-numeric: tabular-nums;
  color: var(--muted);
  min-width: 0;
  overflow-wrap: anywhere;
}
.continuity > * {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 2px 12px;
}
.continuity > strong {
  gap: 6px;
}
.interrupted {
  padding: 8px 10px;
  border-radius: 8px;
  color: var(--warm);
  background: var(--warn-bg);
}
</style>
