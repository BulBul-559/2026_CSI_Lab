<script setup lang="ts">
import { computed } from "vue";
import type { Run } from "./useFieldConsole";
const props = defineProps<{ run: Run }>();
const stats = computed(() => props.run.transfer);
</script>
<template>
  <section v-if="stats" class="transfer" aria-label="缓存回传与归档">
    <div class="flow">
      <strong>批量回传 · RANGE</strong>
      <span v-if="stats.current_window"
        >窗口 {{ stats.current_window }} 帧</span
      >
      <span v-if="stats.shrinks">已缩窗 {{ stats.shrinks }} 次</span>
      <span class="grow" />
      <span>已校验 {{ stats.verified }} / {{ stats.total }} 帧</span>
      <span v-if="stats.fps">{{ stats.fps }} 帧/秒</span>
      <span v-if="stats.eta_seconds != null && stats.eta_seconds > 0"
        >回传约剩 {{ stats.eta_seconds }} 秒</span
      >
    </div>
    <progress
      aria-label="无线缓存已校验帧数"
      :max="stats.total || 1"
      :value="stats.total ? stats.verified : undefined"
    />
    <div v-for="i in run.items" :key="i.role" class="lane">
      <strong>{{ i.role }} 路</strong>
      <template v-if="stats.lanes[i.role]">
        <span
          >已校验 {{ stats.lanes[i.role].verified }} /
          {{ stats.lanes[i.role].total }}</span
        >
        <span v-if="stats.lanes[i.role].fps != null"
          >{{ stats.lanes[i.role].fps }} 帧/秒</span
        >
        <span>补读 {{ stats.lanes[i.role].retries }}</span>
      </template>
      <span v-else>有线</span>
      <span>入库 {{ i.record_count }} 包</span>
      <span v-if="i.end_received">末批已确认</span>
    </div>
    <small v-if="run.state === 'finalizing'">正在封存并复核索引</small>
    <small v-else-if="stats.verified === stats.total"
      >已读完缓存，等待归档确认</small
    >
    <small v-else>回传包含冗余和未配对帧，按各路独立索引计数。</small>
  </section>
</template>
<style scoped>
.transfer {
  display: grid;
  gap: 9px;
  border: 1px solid var(--line);
  padding: 14px;
  border-radius: 10px;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
.lane,
.flow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 6px 12px;
}
progress {
  width: 100%;
  height: 8px;
  min-width: 0;
}
</style>
