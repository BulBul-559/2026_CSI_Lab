<script setup lang="ts">
import { computed } from "vue";
import { inspect, useInventory } from "./devices";
import { legs, type Direction, type Setup } from "./planning";
const props = defineProps<{ set: Setup; direction?: Direction }>();
const { data, issue } = useInventory();
const current = computed(() =>
  legs(props.set, props.direction).map((leg) => ({
    ...inspect(leg, data.value),
    label: leg.label,
  })),
);
</script>
<template>
  <div class="connections">
    <small v-if="issue || !data">{{ issue || "正在读取设备…" }}</small>
    <template v-else>
      <div v-for="(item, i) in current" :key="item.label">
        <strong>{{ i + 1 }} · {{ item.label }}</strong>
        <small>{{ item.labels.join("　") }}</small>
        <small v-if="item.warnings.length" class="issue"
          >{{ item.warnings.join(" · ") }} · 可先规划，连接前需核对</small
        >
      </div>
    </template>
  </div>
</template>
<style scoped>
.connections > div {
  display: grid;
  gap: 3px;
  font-size: 13px;
}
.connections {
  display: grid;
  gap: 6px;
  background: var(--soft);
  padding: 10px 12px;
  border-radius: 8px;
  overflow-wrap: anywhere;
}
</style>
