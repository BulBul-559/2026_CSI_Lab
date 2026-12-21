<script setup lang="ts">
import { Circle, CircleCheck } from "lucide-vue-next";
const ready = defineModel<boolean>({ required: true });
defineProps<{ disabled?: boolean }>();
</script>
<template>
  <button
    type="button"
    class="fieldReady"
    title="位置已就绪并核对现场环境后点击，再次点击取消"
    aria-label="现场环境已就绪"
    :aria-pressed="ready"
    :disabled="disabled"
    @click="ready = !ready"
  >
    <CircleCheck v-if="ready" /><Circle v-else />
    现场环境已就绪
    <span>{{ ready ? "已确认" : "待确认" }}</span>
  </button>
</template>
<style scoped>
.fieldReady {
  container-type: inline-size;
  width: 100%;
  min-height: 46px;
  padding: 8px 12px;
  font-size: 15px;
  color: var(--ink);
  border: 1px solid var(--selection-edge);
  background: var(--panel);
}
.fieldReady span {
  font-size: 12px;
  margin-left: auto;
  color: var(--secondary);
}
.fieldReady[aria-pressed="true"] {
  border-color: var(--success);
  color: var(--success);
  background: var(--success-bg);
}
.fieldReady[aria-pressed="true"] span {
  color: inherit;
}
@container (max-width: 202px) {
  .fieldReady span {
    display: none;
  }
}
@media (max-width: 640px) {
  .fieldReady {
    padding-inline: 4px;
    gap: 4px;
    font-size: 13px;
  }
}
</style>
