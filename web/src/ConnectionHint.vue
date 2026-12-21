<script setup lang="ts">
import { computed } from "vue";
import { inspect, useInventory } from "./devices";
import type { Setup } from "./planning";
const props = defineProps<{ set: Setup }>();
const { data, issue } = useInventory();
const current = computed(() => inspect(props.set, data.value));
</script>
<template>
  <div class="connections">
    <small>{{
      issue || (!data ? "正在读取设备…" : current.labels.join("　"))
    }}</small>
    <small v-if="current.warnings.length"
      >{{ current.warnings.join(" · ") }} · 可先规划，连接前需核对</small
    >
  </div>
</template>
<style scoped>
.connections {
  display: grid;
  gap: 6px;
  background: var(--soft);
  padding: 10px 12px;
  border-radius: 8px;
  overflow-wrap: anywhere;
}
</style>
