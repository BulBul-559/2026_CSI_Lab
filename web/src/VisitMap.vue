<script setup lang="ts">
import { computed, onMounted, shallowRef, ref } from "vue";
import { api, type Scene } from "./api";
import type { Queue, Visit } from "./joint";
import type { Origin } from "./movement";
import type { MapStation, PlanMap, StationState } from "./mapModel";
import StationMap from "./StationMap.vue";

const props = defineProps<{
  queue: Queue;
  visit: Visit;
  onlyNew: boolean;
  previous?: Origin;
  compact: boolean;
  actual: Record<string, string>;
  locked: boolean;
}>();
defineEmits<{ preview: [peeking: boolean] }>();

// A joint queue can visit several Task layouts. Fetch the scene once,
// projecting its own visit order and combined status over that geometry.
const scene = shallowRef<Scene>();
const fault = ref("");
async function load() {
  fault.value = "";
  try {
    const job = await api("jobs/" + props.queue.job_id);
    scene.value = await api<Scene>("scenes/" + job.scene_version_id);
  } catch (e) {
    fault.value = (e as Error).message;
  }
}
onMounted(load);
function visitState(v: Visit): StationState {
  if (v.lines.every((l) => l.state === "accepted")) return "accepted";
  if (v.lines.some((l) => l.state === "review")) return "pending";
  if (v.lines.some((l) => ["failed", "rejected"].includes(l.state)))
    return "retry";
  return "unvisited";
}
const route = computed<PlanMap | undefined>(() => {
  if (!scene.value) return;
  const stations: MapStation[] = [],
    progress: PlanMap["progress"] = {};
  let completed = 0;
  for (const visit of props.queue.visits) {
    const [base, ...ues] = visit.setup.points;
    stations.push({
      station_id: visit.visit_id,
      ordinal: visit.ordinal,
      required: true,
      tx: { ...base, tx_site_id: base.point_id },
      rx: ues.map((p) => ({ ...p, location_id: p.point_id })),
    });
    progress[visit.ordinal] = visitState(visit);
    if (progress[visit.ordinal] === "accepted") completed++;
  }
  return {
    scene: scene.value,
    tx: stations[0].tx!,
    stations,
    progress,
    coverage: { required: stations.length, completed },
    cursor: props.queue.version,
    active: false,
  };
});
const filtered = computed(() =>
  props.onlyNew && route.value
    ? route.value.stations.filter(
        (s) => route.value!.progress[s.ordinal] !== "accepted",
      )
    : undefined,
);
</script>
<template>
  <StationMap
    v-if="route"
    guide
    :compact="compact"
    :route="route"
    :queue="filtered"
    :station-id="visit.visit_id"
    :previous="previous"
    :targets="visit.setup.points"
    :actual="actual"
    :selection-locked="locked"
    @preview="$emit('preview', $event)"
  />
  <div v-else-if="fault" role="alert" class="flow">
    <small>地图读取失败 · {{ fault }}</small
    ><button class="outline" @click="load">重新加载地图</button>
  </div>
  <small v-else>读取站次地图…</small>
</template>
