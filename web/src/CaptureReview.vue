<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { Check, X, ScanLine, ChevronRight } from "lucide-vue-next";
import { busy } from "./api";
import type { Group, Decision } from "./useFieldConsole";
import type { Report } from "./Quality.vue";
import PacketSummary from "./PacketSummary.vue";
import WindowContinuity, { type Continuity } from "./WindowContinuity.vue";
import { sealedCounts } from "./captureCounts";

const props = defineProps<{
  group: Group;
  reports: Report[];
  gaps: number;
  continuity?: Continuity | null;
  disabled: boolean;
}>();
const emit = defineEmits<{ decide: [decision: Decision]; detail: [] }>();
const counts = computed(() => sealedCounts(props.group));
const pending = computed(() => props.group.status === "pending_review");
const revise = ref(false);
const reviewing = computed(() => pending.value || revise.value);
const evidence = ref<Record<string, string>>({});
const reason = ref("");
const lanes = computed(() =>
  props.group.items.map((item) => {
    const m = props.reports.find((q) => q.item_id === item.item_id)?.metrics;
    const quality =
      m && !m.reason && m.correlation
        ? "P05 " +
          m.correlation.p05.toFixed(4) +
          " · CRC " +
          (m.end?.crc_errors ?? "未知") +
          " · 丢弃 " +
          (m.end?.drops ?? "未知")
        : "";
    return { ...item, quality, problem: m?.reason, excluded: m?.excluded };
  }),
);
// Show an editable factual excerpt. A person always makes the decision, and
// an unavailable report cannot silently count as supporting evidence.
watch(
  () =>
    [props.group.status, ...props.reports.map((q) => q.quality_id)].join("/"),
  () => {
    evidence.value = Object.fromEntries(
      lanes.value.map((i) => [i.item_id, i.quality]),
    );
    reason.value = "";
    revise.value = false;
  },
  { immediate: true },
);
const incomplete = computed(
  () =>
    busy.value ||
    props.disabled ||
    lanes.value.some((i) => !evidence.value[i.item_id]?.trim()),
);
function decide(decision: Decision["decision"]) {
  if (
    decision === "rejected" &&
    !window.confirm("确认整组拒收？将保留原始记录和拒收原因。")
  )
    return;
  emit("decide", {
    decision,
    evidence: { ...evidence.value },
    reason: reason.value.trim(),
  });
}
</script>
<template>
  <section class="review">
    <div class="line">
      <h2><ScanLine />自动质检</h2>
      <button class="link" @click="emit('detail')">
        查看报告<ChevronRight />
      </button>
    </div>
    <PacketSummary :stats="counts" />
    <p v-if="group.failure" class="warning">{{ group.failure }}</p>
    <WindowContinuity :summary="continuity" />
    <p v-if="gaps" class="warning">
      全组有效序号并集缺口 {{ gaps }}，请核对报告。
    </p>
    <article v-for="i in lanes" :key="i.item_id" class="receipt">
      <strong>{{ i.role }} 路</strong>
      <span
        >实收 {{ i.record_count }} 包 · 有效 {{ i.valid_count }} 包<template
          v-if="counts.paired"
        >
          · 未配对 {{ i.unmatched_count }} 包</template
        ></span
      >
      <small v-if="i.excluded">排除 {{ i.excluded }} 包</small>
      <small v-if="i.missing_reason || i.problem" class="warning">{{
        i.missing_reason || i.problem
      }}</small>
      <input
        v-if="reviewing"
        maxlength="160"
        :aria-label="i.role + ' 路判断依据'"
        :placeholder="i.role + ' 路判断依据'"
        v-model.trim="evidence[i.item_id]"
        :disabled="busy || disabled"
      />
      <small v-else-if="i.quality">{{ i.quality }}</small>
    </article>
    <template v-if="reviewing">
      <small>判断依据可修改。P05 为复相关幅值的第 5 百分位。</small>
      <input
        v-model="reason"
        placeholder="拒收或修订原因"
        aria-label="拒收或修订原因"
        :disabled="busy || disabled"
      />
      <div class="decision">
        <button
          class="outline reject"
          :disabled="incomplete || !reason.trim()"
          @click="decide('rejected')"
        >
          <X />整组拒收
        </button>
        <button
          class="primary"
          :disabled="incomplete || (!pending && !reason.trim())"
          @click="decide('accepted')"
        >
          <Check />整组通过
        </button>
      </div>
    </template>
    <button
      v-if="!pending && group.status !== 'incomplete'"
      class="link revision"
      @click="revise = !revise"
    >
      {{ revise ? "取消修订" : "修订审核" }}
    </button>
    <p v-else-if="group.status === 'incomplete'" class="warning">
      本组未收全，请核对后原站复采。
    </p>
  </section>
</template>
<style scoped>
.review,
.receipt {
  display: grid;
  gap: 10px;
  min-width: 0;
}
.review {
  overflow-wrap: anywhere;
}
h2,
.line {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 6px;
}
h2 svg {
  width: 20px;
  color: var(--accent);
}
.receipt {
  grid-template-columns: auto minmax(0, 1fr);
  align-items: baseline;
  gap: 4px 8px;
}
.receipt span {
  font-size: 12px;
  color: var(--secondary);
}
.receipt input,
.receipt small {
  grid-column: 1/-1;
}
.review input {
  padding: 7px 9px;
  font-size: 13px;
}
.warning,
.reject {
  color: var(--bad);
}
.decision {
  display: grid;
  grid-template-columns: 1fr 1.2fr;
  gap: 9px;
}
.revision {
  justify-self: end;
}
.review :deep(.packet-summary) {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 4px 8px;
  background: var(--soft);
  padding: 10px;
  border-radius: 8px;
  font-size: 13px;
}
@media (max-width: 620px) {
  .review {
    gap: 8px;
  }
  .review input {
    font-size: 16px;
  }
  .decision {
    padding: 6px 0 max(6px, env(safe-area-inset-bottom));
    background: var(--panel);
  }
  .decision button {
    padding-inline: 5px;
  }
}
</style>
