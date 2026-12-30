<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { Activity, Expand, Shrink } from "lucide-vue-next";
import type { SealedCounts } from "./captureCounts";
import Waves from "./Waves.vue";
const props = defineProps<{
  active: boolean;
  visible: string;
  counts?: SealedCounts;
  archived: boolean;
  incomplete: boolean;
  session: boolean;
  recording: boolean;
  cached: boolean;
}>();
const expanded = defineModel<boolean>("expanded", { required: true });
// Keep an opened recording mounted when moving between its map and reports.
// Unviewed archives and live streams on the map do not need an iframe.
const viewed = ref("");
watch(
  [() => props.active, () => props.visible],
  ([panel, source]) => {
    if (panel && source) viewed.value = source;
  },
  { immediate: true },
);

const showingWave = computed(
  () =>
    !!props.visible &&
    (props.active || (props.archived && viewed.value === props.visible)),
);
</script>
<template>
  <template v-if="active">
    <div v-if="!visible" class="panelBox placeholder">
      <Activity />
      <strong>{{
        archived
          ? "没有可回放的有效包"
          : cached
            ? "无线缓存，封存后回放"
            : "等待 CSI"
      }}</strong>
      <p v-if="!archived && !session">
        连接任务设备后，可查看 USB 接收板的实时波形。
      </p>
      <p v-else-if="!recording && !archived && cached">
        缓存数据在录制结束后回传。
      </p>
    </div>
    <button
      v-else
      class="link enlarge"
      :aria-expanded="expanded"
      @click="expanded = !expanded"
    >
      <Shrink v-if="expanded" /><Expand v-else />{{
        expanded ? "收起波形" : "展开全部波形"
      }}
    </button>
  </template>
  <div
    v-if="showingWave"
    v-show="active"
    class="signal"
    :class="{ expanded, capturing: recording }"
  >
    <Waves
      :key="visible"
      :path="visible"
      field
      :mixed="cached && !archived"
      :total="counts?.replay"
      :unit="incomplete ? '个事件' : counts?.paired ? '对' : '包'"
      :incomplete="incomplete"
    />
  </div>
</template>
<style scoped>
.enlarge {
  justify-self: end;
  font-size: 13px;
}
.signal {
  min-width: 0;
  border-radius: 12px;
}
.signal:not(.expanded) {
  overflow-y: auto;
  max-height: max(320px, calc(100dvh - 250px));
}
.signal.capturing:not(.expanded) {
  max-height: max(240px, calc(100dvh - 400px));
}
.signal:not(.expanded) :deep(.waves .tools) {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--panel);
  padding-block: 5px;
}
.placeholder {
  align-content: center;
  justify-items: center;
  min-height: 280px;
  color: var(--ink);
  background: var(--soft);
}
.placeholder svg {
  width: 40px;
  height: 40px;
  color: var(--accent);
}
.placeholder p {
  color: var(--secondary);
  text-align: center;
}
@media (max-width: 800px) {
  .signal:not(.expanded) {
    /* Keep one complete spectrum and its axis visible above the review. */
    max-height: clamp(372px, 44svh, 460px);
  }
  .signal.capturing:not(.expanded) {
    max-height: clamp(320px, 52svh, 530px);
  }
  .placeholder {
    min-height: 180px;
  }
}
</style>
