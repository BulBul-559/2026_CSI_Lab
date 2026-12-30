<script setup lang="ts">
import { computed, onBeforeUnmount, ref, shallowRef } from "vue";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import { previewStreamWindow, type StreamNavigation } from "./iqStreamWindow";

const props = defineProps<{
  navigation: StreamNavigation;
  raw: File;
  order: "IQ" | "QI";
  rate: number;
  initial?: IQResult;
  longestStart?: number | null;
  endKnown: boolean;
}>();

// This component is mounted once per successfully checked set of input files.
// Never infer a tail from the capture duration requested by the operator.
const { spans, end_pair: end } = props.navigation;
const windowSize = 179456;
const longest = spans.findIndex(([start]) => start === props.longestStart);
const segment = ref(longest);
const range = computed(() => spans[segment.value]);
const draft = ref(String(props.longestStart ?? ""));
const view = shallowRef<IQResult | undefined>(props.initial);
const busy = ref(false),
  error = ref("");
let request: AbortController | undefined;
function invalidate() {
  request?.abort();
  request = undefined;
  busy.value = false;
  error.value = "";
  view.value = undefined;
}
onBeforeUnmount(invalidate);
async function locate() {
  invalidate();
  const start = Number(draft.value);
  if (
    !/^\d+$/.test(draft.value) ||
    !Number.isSafeInteger(start) ||
    !range.value ||
    start < range.value[0] ||
    start >= range.value[1]
  ) {
    error.value = "起点须为所选连续段内的整数，不能落入缺口或包含右端点。";
    return;
  }
  const operation = new AbortController();
  request = operation;
  busy.value = true;
  try {
    const result = await previewStreamWindow(
      props.raw,
      props.navigation,
      props.order,
      start,
      operation.signal,
    );
    if (request === operation) view.value = result;
  } catch (e) {
    if (request === operation) error.value = (e as Error).message;
  } finally {
    if (request === operation) {
      request = undefined;
      busy.value = false;
    }
  }
}
function select(index: number, atTail = false) {
  const [first, last] = spans[index];
  segment.value = index;
  draft.value = String(atTail ? Math.max(first, last - windowSize) : first);
  void locate();
}
const shown = computed(() => Number(draft.value));
const gaps: { first: number; last: number; next: number }[] = [];
let previous = 0;
for (const [index, [first, last]] of spans.entries()) {
  if (first > previous)
    gaps.push({ first: previous, last: first, next: index });
  previous = last;
}
if (previous < end)
  gaps.push({ first: previous, last: end, next: spans.length });

// A single area path shows the fraction received in each bin, even when
// thousands of holes fit in one screen. Exact ranges are paged separately.
const bins = 1024;
const coverage = computed(() => {
  const density = new Float64Array(bins);
  for (const [start, stop] of spans) {
    const left = (start / end) * bins,
      right = (stop / end) * bins;
    for (let i = Math.floor(left); i < right; ++i) {
      density[i] += Math.min(i + 1, right) - Math.max(i, left);
    }
  }
  let path = "M0 100";
  for (const amount of density)
    path += "V" + Math.round((1 - amount) * 100) + "h1";
  return path + "V100Z";
});
const mode = ref<"gaps" | "spans">(gaps.length ? "gaps" : "spans");
const count = computed(() =>
  mode.value === "gaps" ? gaps.length : spans.length,
);
const pageSize = 8;
const page = ref(1),
  targetPage = ref(1);
const pageCount = computed(() => Math.ceil(count.value / pageSize));
const rows = computed(() => {
  const offset = (page.value - 1) * pageSize;
  return Array.from(
    { length: Math.min(pageSize, count.value - offset) },
    (_, n) => {
      const index = offset + n;
      if (mode.value === "gaps") return { index, ...gaps[index] };
      const [first, last] = spans[index];
      return { index, first, last, next: index };
    },
  );
});
function showPage(number: number) {
  if (!Number.isInteger(number) || number < 1 || number > pageCount.value)
    return;
  page.value = targetPage.value = number;
}
function list(next: "gaps" | "spans") {
  mode.value = next;
  showPage(next === "spans" ? Math.floor(segment.value / pageSize) + 1 : 1);
}
const seconds = (pairs: number) => Number((pairs / props.rate).toFixed(8));
</script>

<template>
  <div class="timeline lined">
    <div class="flow between">
      <h2>长流时间轴</h2>
      <small class="flow key">
        <span><i />实收</span>
        <span><i class="gap" />已知缺口</span>
        <span v-if="view"><i class="window" />预览窗口</span>
      </small>
    </div>
    <template v-if="end">
      <div class="track">
        <svg
          role="img"
          :aria-label="`已索引至 ${end} 对，${spans.length} 段实收，${gaps.length} 处缺口`"
          :viewBox="`0 0 ${bins} 100`"
          preserveAspectRatio="none"
        >
          <path :d="coverage" fill="var(--accent)" />
        </svg>
        <i
          v-if="view"
          class="window"
          :style="{
            left: Math.min(100, (shown / end) * 100) + '%',
            width: (view.sample_count / end) * 100 + '%',
          }"
        />
      </div>
      <small class="flow between">
        <span>0 s</span><span>索引末端 {{ end }} · {{ seconds(end) }} s</span>
      </small>
      <small
        >按时间聚合显示实收比例。下列样本编号从 0 开始，每点一对
        I/Q，区间含起点、不含终点。</small
      >
    </template>
    <p v-if="!spans.length" class="issue">没有实收样本，无法预览波形。</p>
    <p v-if="!endKnown" class="issue">
      末尾未知，索引之后的时长和缺失量均未计入。
    </p>

    <details v-if="count">
      <summary>
        逐段查看 · {{ gaps.length }} 处缺口 · {{ spans.length }} 个连续段
      </summary>
      <div class="flow between controls">
        <div class="switch">
          <button
            type="button"
            :disabled="!gaps.length"
            :class="{ on: mode === 'gaps' }"
            :aria-pressed="mode === 'gaps'"
            @click="list('gaps')"
          >
            缺口
          </button>
          <button
            type="button"
            :disabled="!spans.length"
            :class="{ on: mode === 'spans' }"
            :aria-pressed="mode === 'spans'"
            @click="list('spans')"
          >
            连续段
          </button>
        </div>
        <form
          v-if="pageCount > 1"
          class="flow"
          @submit.prevent="showPage(targetPage)"
        >
          <button
            type="button"
            class="outline"
            :disabled="page === 1"
            @click="showPage(page - 1)"
          >
            上一页
          </button>
          <span>{{ page }} / {{ pageCount }} 页</span>
          <button
            type="button"
            class="outline"
            :disabled="page === pageCount"
            @click="showPage(page + 1)"
          >
            下一页
          </button>
          <input
            type="number"
            aria-label="目标页码"
            v-model.number="targetPage"
            min="1"
            :max="pageCount"
            required
          />
          <button type="submit" class="outline">跳转</button>
        </form>
      </div>
      <ol :aria-label="mode === 'gaps' ? '缺口位置' : '连续段位置'">
        <li
          v-for="{ index, first, last, next } in rows"
          :key="index"
          class="flow"
        >
          <b
            >#{{ index + 1 }}
            <template v-if="mode === 'gaps'">{{
              first === 0 && last === end
                ? "全段"
                : first === 0
                  ? "开头"
                  : last === end
                    ? "末端"
                    : ""
            }}</template></b
          >
          <span>[{{ first }}, {{ last }})</span>
          <small>{{ last - first }} 对 · {{ seconds(last - first) }} s</small>
          <div class="actions" v-if="mode === 'gaps' && spans.length">
            <button
              type="button"
              class="outline"
              :disabled="next === 0"
              @click="select(next - 1, true)"
            >
              前一段末尾
            </button>
            <button
              type="button"
              class="outline"
              :disabled="next === spans.length"
              @click="select(next)"
            >
              后一段开头
            </button>
          </div>
          <button
            v-else-if="mode === 'spans'"
            type="button"
            class="outline actions"
            :aria-pressed="segment === index"
            :class="{ on: segment === index }"
            @click="select(index)"
          >
            查看段首
          </button>
        </li>
      </ol>
    </details>

    <template v-if="range">
      <div class="flow between">
        <b>连续段 #{{ segment + 1 }} · [{{ range[0] }}, {{ range[1] }})</b>
        <button type="button" class="link" @click="select(longest)">
          返回最长段
        </button>
      </div>
      <form class="flow position" @submit.prevent="locate">
        <label
          >绝对样本起点<input
            type="text"
            inputmode="numeric"
            v-model="draft"
            @input="invalidate"
        /></label>
        <button class="primary" type="submit">定位窗口</button>
        <small
          >每窗最多 179,456 对，到本段末尾结束。图中时间从窗口起点计。</small
        >
      </form>
      <div v-if="busy" class="flow" role="status">
        核验所选窗口中…
        <button type="button" class="outline" @click="invalidate">
          取消预览
        </button>
      </div>
      <p v-if="error" role="alert">{{ error }}</p>
      <template v-if="view">
        <small class="current"
          >预览{{ segment === longest ? "最长连续段" : "连续段" }} · 从样本
          {{ shown }} 起的 {{ view.sample_count }} 点 ·
          {{ view.order }} 顺序未经硬件核验</small
        >
        <IQPlots :data="view" />
      </template>
    </template>
  </div>
</template>

<style scoped>
.timeline {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 9px;
  font-variant-numeric: tabular-nums;
}
.between {
  justify-content: space-between;
}
.timeline .flow {
  gap: 6px 12px;
}
.key i {
  display: inline-block;
  width: 10px;
  height: 10px;
  margin-right: 5px;
  background: var(--accent);
}
.track {
  position: relative;
  height: 34px;
  margin-top: 4px;
}
.track svg {
  display: block;
  width: 100%;
  height: 100%;
}
.track svg,
.key .gap {
  background: var(--warm);
}
.key .window,
.track .window {
  background: var(--success);
}
.track .window {
  position: absolute;
  bottom: -5px;
  height: 4px;
  min-width: 3px;
  max-width: 100%;
  left: 0;
}
summary {
  cursor: pointer;
  color: var(--accent);
  font-weight: 600;
  padding: 7px 0;
}
.controls {
  margin: 4px 0 9px;
}
.controls input {
  width: 6em;
}
ol {
  margin: 0;
  padding: 0;
  list-style: none;
}
li {
  border-top: 1px solid var(--line);
  padding: 6px 0;
}
li b {
  min-width: 4.5em;
}
.actions {
  display: flex;
  gap: 5px;
  margin-left: auto;
  flex-wrap: wrap;
}
.actions button {
  font-size: 13px;
}
.position {
  align-items: end;
}
.position label {
  flex: 0 1 14em;
}
.position small {
  flex: 1 1 18em;
  align-self: center;
}
.current {
  color: var(--accent);
}
[role="alert"] {
  color: var(--bad);
}
@media (max-width: 550px) {
  .position label {
    flex: 1 1 7em;
  }
  .timeline .flow {
    gap: 6px 8px;
  }
  li small {
    width: 100%;
  }
}
</style>
