<script setup lang="ts">
import { ref } from "vue";
import type { Group, Decision } from "./useFieldConsole";
import type { Continuity } from "./WindowContinuity.vue";
import CaptureReview from "./CaptureReview.vue";
import Quality, { type Report } from "./Quality.vue";
import Waves from "./Waves.vue";

export type RecordView = {
  g: Group;
  reports: Report[];
  gaps: number;
  continuity?: Continuity | null;
};

defineProps<{ current: RecordView; canReview: boolean }>();
const emit = defineEmits<{ close: []; decide: [decision: Decision] }>();
const report = ref(false);
</script>
<template>
  <section class="paper stack">
    <div class="flow">
      <h2>Package · {{ current.g.package_id.slice(-8) }}</h2>
      <small>{{ current.g.matched }} 个共同事件</small
      ><span class="grow" /><button class="outline" @click="emit('close')">
        关闭详情
      </button>
    </div>
    <CaptureReview
      v-if="current.g.status === 'pending_review'"
      :group="current.g"
      :reports="current.reports"
      :gaps="current.gaps"
      :continuity="current.continuity"
      :disabled="!canReview"
      @detail="report = !report"
      @decide="emit('decide', $event)"
    />
    <Quality
      v-if="report || current.g.status !== 'pending_review'"
      :reports="current.reports"
      :gaps="current.gaps"
      :continuity="current.continuity"
    />
    <Waves
      v-if="current.g.matched"
      :path="'packages/' + current.g.package_id"
      :total="Math.min(current.g.matched, current.g.target_count)"
      :unit="current.g.items.length === 2 ? '对' : '包'"
      :incomplete="current.g.status === 'incomplete'"
    />
  </section>
</template>
<style scoped>
@media (max-width: 640px) {
  .flow {
    gap: 8px;
  }
}
</style>
