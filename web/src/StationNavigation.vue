<script setup lang="ts">
import { computed, ref } from "vue";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  ChevronDown,
  Radio,
  Square,
} from "lucide-vue-next";
import { labels } from "./useFieldConsole";
import type { MapStation, PlanCoverage } from "./mapModel";

const props = defineProps<{
  ordinal?: number;
  total: number;
  queue: MapStation[];
  onlyNew: boolean;
  visitState: string;
  coverage?: PlanCoverage;
  blocked: boolean;
  sessionState?: string;
  showStop: boolean;
  stopDisabled: boolean;
}>();
const emit = defineEmits<{
  back: [];
  select: [station: MapStation];
  stop: [];
}>();
const stationBar = ref<HTMLElement>();
defineExpose({
  isPinned: () => stationBar.value?.getBoundingClientRect().top === 0,
});
const jumpInput = ref<number>(),
  jumping = ref(false);
const prevVisit = computed(() =>
  props.queue.filter((s) => s.ordinal < (props.ordinal || 0)).at(-1),
);
const nextVisit = computed(() =>
  props.queue.find((s) => s.ordinal > (props.ordinal || 0)),
);
const state = computed(() =>
  props.visitState === "skipped"
    ? "已跳过"
    : labels[props.visitState] || "未采样",
);

function jump(ordinal?: number) {
  if (props.blocked) return;
  const target = props.queue.find((s) => s.ordinal === ordinal);
  if (!target) return;
  jumping.value = false;
  emit("select", target);
}
</script>
<template>
  <div
    class="stationBar"
    ref="stationBar"
    role="navigation"
    aria-label="切换站次"
  >
    <button class="outline backButton" aria-label="返回" @click="emit('back')">
      <ArrowLeft /><span>返回</span>
    </button>
    <h1>现场采集</h1>
    <template v-if="ordinal != null">
      <div class="cycling">
        <button
          class="outline"
          aria-label="上一站"
          :disabled="blocked || !prevVisit"
          @click="jump(prevVisit?.ordinal)"
        >
          <ChevronLeft /><span>上一站</span>
        </button>
        <button
          class="ordinal"
          :aria-expanded="jumping"
          :disabled="blocked || !total"
          @click="
            jumpInput = ordinal;
            jumping = !jumping;
          "
        >
          <strong>第 {{ ordinal }} 站</strong
          ><span v-if="total">{{
            onlyNew ? "待采 " + queue.length : "/ " + total
          }}</span
          ><ChevronDown />
        </button>
        <button
          class="outline"
          aria-label="下一站"
          :disabled="blocked || !nextVisit"
          @click="jump(nextVisit?.ordinal)"
        >
          <span>下一站</span><ChevronRight />
        </button>
        <form
          v-if="jumping"
          @submit.prevent="jump(jumpInput)"
          class="picker"
          @keydown.esc="jumping = false"
        >
          <select
            v-if="onlyNew"
            v-model.number="jumpInput"
            aria-label="跳转站号"
          >
            <option v-for="v in queue" :key="v.station_id" :value="v.ordinal">
              第 {{ v.ordinal }} 站
            </option>
          </select>
          <input
            v-else
            type="number"
            v-model.number="jumpInput"
            aria-label="跳转站号"
            min="1"
            :max="total"
            required
          />
          <button
            class="primary"
            :disabled="!queue.some((v) => v.ordinal === jumpInput)"
          >
            前往
          </button>
          <button type="button" @click="jumping = false">取消</button>
        </form>
      </div>
      <span class="visitStatus" role="status" :class="visitState">{{
        state
      }}</span>
      <div v-if="coverage" class="coverage">
        <template v-if="coverage.required">
          <span
            >已采样 {{ coverage.completed }} / {{ coverage.required }} 站</span
          >
          <progress
            aria-label="全计划已采样站次"
            :max="coverage.required"
            :value="coverage.completed"
          />
        </template>
        <span v-else>无必采项</span>
      </div>
    </template>
    <span class="grow" />
    <template v-if="sessionState">
      <span class="stationLink"><Radio />{{ labels[sessionState] }}</span>
      <button
        v-if="showStop"
        class="outline stop"
        :disabled="stopDisabled"
        @click="emit('stop')"
      >
        <Square />停止会话
      </button>
    </template>
  </div>
</template>
<style scoped>
.stationBar,
.stationLink,
.cycling,
.picker {
  display: flex;
  align-items: center;
  gap: 10px;
}
.stationBar {
  position: sticky;
  top: 0;
  z-index: 20;
  gap: 16px;
  min-height: var(--toolbar);
  background: var(--page);
  border-bottom: 1px solid var(--line);
}
.stationBar h1 {
  font-size: 21px;
}
.stationLink {
  color: var(--accent);
  font-weight: 600;
  gap: 6px;
}
.stationLink svg {
  width: 17px;
}
.cycling {
  position: relative;
  padding-left: 16px;
  border-left: 1px solid var(--line);
  gap: 6px;
  font-variant-numeric: tabular-nums;
}
.cycling button {
  height: 42px;
  font-size: 15px;
}
.ordinal span {
  color: var(--secondary);
  font-size: 14px;
}
.picker {
  top: calc(100% + 5px);
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
  padding: 12px;
  width: 250px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: 0 10px 24px #12263b20;
}
.visitStatus {
  color: var(--accent);
  background: var(--shade);
  border-radius: 18px;
  padding: 4px 12px;
  font-size: 14px;
  font-weight: 600;
}
.visitStatus.unvisited,
.visitStatus.skipped,
.visitStatus.cancelled {
  background: var(--soft);
  color: var(--secondary);
}
.visitStatus.accepted {
  background: var(--success-bg);
  color: var(--success);
}
.visitStatus.pending_review {
  background: var(--warn-bg);
  color: var(--warm);
}
.visitStatus.rejected,
.visitStatus.incomplete,
.visitStatus.failed,
.visitStatus.interrupted {
  background: var(--bad-bg);
  color: var(--bad);
}
.coverage {
  display: grid;
  gap: 3px;
  font-size: 13px;
  font-weight: 500;
  color: var(--secondary);
}
.coverage progress {
  height: 7px;
  width: 144px;
}
@media (max-width: 1200px) {
  .stationBar {
    gap: 10px;
  }
  .stationBar h1,
  .backButton span,
  .stationLink {
    display: none;
  }
}
@media (max-width: 950px) {
  .cycling {
    padding: 0;
    border: 0;
  }
  .cycling button {
    padding-inline: 7px;
  }
  .coverage progress {
    width: 110px;
  }
}
@media (max-width: 800px) {
  .stationBar {
    flex-wrap: wrap;
    padding-block: 7px;
    gap: 6px;
  }
  .stationBar .stop,
  .backButton {
    padding: 7px;
  }
  .ordinal {
    gap: 4px;
  }
  .stationBar .visitStatus {
    font-size: 12px;
    padding: 4px 9px;
  }
  .coverage {
    font-size: 12px;
  }
}
@media (max-width: 665px) {
  .stationBar .cycling button {
    min-width: 44px;
    min-height: 44px;
    padding-inline: 6px;
  }
  .cycling .outline span {
    display: none;
  }
  .cycling {
    gap: 2px;
  }
  .stationBar .coverage {
    order: 1;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-basis: 100%;
  }
  .coverage progress {
    flex: 1;
  }
  .stationBar .stop {
    font-size: 12px;
  }
  .stationBar .stop svg {
    display: none;
  }
}
@media (max-width: 405px) {
  .stationBar {
    gap: 4px;
  }
  .stationBar .backButton {
    padding-inline: 5px;
  }
  .ordinal span {
    display: none;
  }
  .stationBar .visitStatus {
    padding-inline: 6px;
  }
  .stationBar .cycling button {
    font-size: 14px;
  }
}
</style>
