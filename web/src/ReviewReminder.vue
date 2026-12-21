<script setup lang="ts">
import { ArrowRight, ClipboardCheck } from "lucide-vue-next";
import type { PendingReview } from "./useSummaryFeed";

defineProps<{
  pending: PendingReview;
  count: number;
  updating: boolean;
  scopedToJob?: boolean;
}>();
defineEmits<{ open: [packageId: string] }>();
</script>

<template>
  <section class="paper flow pending-review" aria-label="待复核记录">
    <ClipboardCheck aria-hidden="true" />
    <div class="grow">
      <strong
        >{{ scopedToJob ? "本 Job 待复核" : "全系统待复核" }}
        {{ count }} 组</strong
      >
      <h2>
        {{ pending.project_name }} · {{ pending.job_name }} ·
        {{ pending.task_name || "未命名任务" }}
      </h2>
      <small>
        第 {{ pending.ordinal }} 站 · {{ pending.required ? "必采" : "选采" }}
        <template v-if="pending.archived"> · 项目已归档</template>
        · 请先复核，再开始下一站
      </small>
    </div>
    <button
      class="primary"
      :disabled="updating"
      @click="$emit('open', pending.package_id)"
    >
      {{ pending.queue_id ? "前往队列复核" : "前往复核" }}<ArrowRight />
    </button>
  </section>
</template>

<style scoped>
.pending-review {
  border-left: 4px solid var(--warm);
  overflow-wrap: anywhere;
}
.pending-review strong,
.pending-review > svg {
  color: var(--warm);
}
.pending-review .grow {
  min-width: 0;
  flex-basis: 18rem;
}
h2 {
  margin: 5px 0 2px;
}
button {
  min-height: 44px;
}
@media (max-width: 600px) {
  .pending-review > svg {
    display: none;
  }
  button {
    width: 100%;
  }
}
</style>
