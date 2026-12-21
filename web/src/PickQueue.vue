<script setup lang="ts">
import { computed, ref, watch } from "vue";
import {
  ArrowDown,
  ArrowUp,
  GripVertical,
  Trash2,
  Undo2,
} from "lucide-vue-next";
import type { XYZ } from "./api";

const props = defineProps<{ points: XYZ[]; measure: boolean }>();
const dragged = ref<number>(),
  dropping = ref<number>(),
  list = ref<HTMLOListElement>();
const length = computed(() => {
  let total = 0;
  for (let i = 1; i < props.points.length; i++)
    total += Math.hypot(
      ...props.points[i].map((v, k) => v - props.points[i - 1][k]),
    );
  return props.points.length > 1 ? total.toFixed(3) + " m" : "—";
});
watch(
  () => props.points.length,
  (n, last) => {
    if (n > last && list.value) list.value.scrollTop = list.value.scrollHeight;
  },
  { flush: "post" },
);
function start(event: DragEvent, index: number) {
  dragged.value = index;
  if (event.dataTransfer) {
    event.dataTransfer.effectAllowed = "move";
    event.dataTransfer.setData("text/plain", String(index + 1));
  }
}
function finish() {
  dropping.value = dragged.value = undefined;
}
function move(from: number | undefined, to: number) {
  if (
    from !== undefined &&
    to !== from &&
    to >= 0 &&
    to < props.points.length
  ) {
    const [p] = props.points.splice(from, 1);
    props.points.splice(to, 0, p);
  }
  finish();
}
</script>
<template>
  <div class="queue">
    <p>依次点击{{ measure ? "测量点" : "轨迹折点" }}，拖动列表可调整顺序。</p>
    <div class="row count">
      <b>拾取点 {{ points.length }}</b>
      <span class="grow" />
      <button v-if="points.length" class="link" @click="points.pop()">
        <Undo2 />撤销末点
      </button>
      <button v-if="points.length" class="link" @click="points.splice(0)">
        清空
      </button>
    </div>
    <ol ref="list" aria-label="拾取点队列">
      <li
        v-for="(p, i) in points"
        :key="i"
        draggable="true"
        :class="{
          dragging: dragged === i,
          dropping: dropping === i && dragged !== i,
        }"
        @dragstart="start($event, i)"
        @dragover.prevent="dropping = i"
        @dragend="finish"
        @drop.prevent="move(dragged, i)"
      >
        <GripVertical aria-hidden="true" />
        <span>{{ i + 1 }}</span>
        <small :title="p.join(' / ')">{{
          p.map((x) => x.toFixed(2)).join(" / ")
        }}</small>
        <button
          :aria-label="'上移第' + (i + 1) + '个拾取点'"
          :disabled="!i"
          @click="move(i, i - 1)"
        >
          <ArrowUp />
        </button>
        <button
          :aria-label="'下移第' + (i + 1) + '个拾取点'"
          :disabled="i === points.length - 1"
          @click="move(i, i + 1)"
        >
          <ArrowDown />
        </button>
        <button
          :aria-label="'删除第' + (i + 1) + '个拾取点'"
          @click="points.splice(i, 1)"
        >
          <Trash2 />
        </button>
      </li>
    </ol>
    <div class="length" v-if="measure" aria-live="polite">
      {{ points.length > 2 ? "累计距离" : "距离" }} {{ length }}
    </div>
  </div>
</template>
<style scoped>
.queue {
  font-size: 13px;
  min-width: 0;
}
.count {
  margin-top: 10px;
}
.count button {
  font-size: 12px;
  gap: 4px;
}
ol {
  padding: 0;
  margin: 8px 0 0;
  max-height: 250px;
  overflow: auto;
  overscroll-behavior: contain;
}
li {
  display: flex;
  align-items: center;
  gap: 1px;
  padding-block: 6px;
  border-top: 1px solid var(--line);
  cursor: grab;
}
li > svg {
  width: 14px;
  height: 16px;
  color: var(--secondary);
  flex: none;
}
li span {
  color: var(--accent);
  font-weight: bold;
  min-width: 18px;
}
li button {
  padding: 4px 3px;
}
li button svg {
  width: 14px;
  height: 15px;
}
li button:last-child:hover {
  color: var(--bad);
  background: var(--bad-bg);
}
small {
  flex: auto;
  min-width: 0;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
.length {
  margin-top: 12px;
  color: var(--accent);
  font-weight: 650;
  background: var(--shade);
  border-radius: 8px;
  padding: 11px;
  font-size: 15px;
}
.dragging {
  opacity: 0.55;
}
.dropping {
  background: var(--shade);
  box-shadow: inset 3px 0 var(--accent);
}
@media (pointer: coarse) {
  li button {
    padding: 8px;
  }
}
</style>
