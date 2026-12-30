<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { ArrowUp, ArrowDown, GripVertical, Trash2 } from "lucide-vue-next";
import { label, type Visit } from "./joint";
const props = defineProps<{
  visits: Visit[];
  onlyNew: boolean;
  simple: boolean;
  editable: boolean;
  pending: boolean;
}>();
const emit = defineEmits<{
  select: [id: string];
  move: [from: number, to: number];
  discard: [];
}>();
const page = ref(0);
const visibleVisits = computed(() =>
  props.visits.filter(
    (v) => !props.onlyNew || v.lines.some((l) => l.state !== "accepted"),
  ),
);
watch(
  () => props.onlyNew,
  () => (page.value = 0),
);
watch(
  visibleVisits,
  (list) =>
    (page.value = Math.max(
      0,
      Math.min(page.value, Math.ceil(list.length / 12) - 1),
    )),
);
const route = computed(() =>
  visibleVisits.value.slice(page.value * 12, page.value * 12 + 12),
);
const frozen = (v?: Visit) =>
  !v ||
  props.simple ||
  props.onlyNew ||
  !props.editable ||
  v.lines.some((l) => l.attempts > 0);

const dragging = ref<number>();
function drop(to: number) {
  const from = dragging.value;
  dragging.value = undefined;
  if (
    from !== undefined &&
    !frozen(props.visits[from]) &&
    !frozen(props.visits[to])
  )
    emit("move", from, to);
}
</script>
<template>
  <details class="paper">
    <summary>全部到访与排序　{{ visits.length }} 站</summary>
    <div
      class="flow lined"
      v-for="v in route"
      :key="v.visit_id"
      :draggable="!frozen(v)"
      @dragstart="dragging = v.ordinal - 1"
      @dragend="dragging = undefined"
      @dragover.prevent
      @drop.prevent="drop(v.ordinal - 1)"
    >
      <div class="row controls" v-if="!frozen(v)">
        <GripVertical />
        <button
          class="icon"
          aria-label="到访上移"
          :disabled="v.ordinal === 1 || frozen(visits[v.ordinal - 2])"
          @click="emit('move', v.ordinal - 1, v.ordinal - 2)"
        >
          <ArrowUp />
        </button>
        <button
          class="icon"
          aria-label="到访下移"
          :disabled="v.ordinal === visits.length || frozen(visits[v.ordinal])"
          @click="emit('move', v.ordinal - 1, v.ordinal)"
        >
          <ArrowDown />
        </button>
      </div>
      <button
        class="link"
        :disabled="!editable"
        @click="emit('select', v.visit_id)"
      >
        #{{ v.ordinal }}　{{ label(v) }}
      </button>
      <span class="grow" /><small
        >通过 {{ v.lines.filter((l) => l.state === "accepted").length }} /
        {{ v.lines.length }}</small
      >
    </div>
    <small v-if="!visibleVisits.length">当前筛选已无待采站。</small>
    <div class="flow lined">
      <button class="outline" :disabled="page === 0" @click="page--">
        上一页</button
      >{{ page + 1 }} / {{ Math.max(1, Math.ceil(visibleVisits.length / 12))
      }}<button
        class="outline"
        :disabled="(page + 1) * 12 >= visibleVisits.length"
        @click="page++"
      >
        下一页</button
      ><span class="grow" /><button
        class="link"
        :disabled="!editable || pending"
        @click="emit('discard')"
      >
        <Trash2 />移除队列
      </button>
    </div>
  </details>
</template>
<style scoped>
summary {
  cursor: pointer;
  font-size: 15px;
  font-weight: 600;
}
.lined {
  margin: 12px 0;
}
@media (max-width: 640px) {
  .flow {
    gap: 8px;
  }
  .row {
    white-space: normal;
  }
}
</style>
