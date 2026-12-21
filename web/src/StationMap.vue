<script setup lang="ts">
import {
  computed,
  ref,
  shallowRef,
  onMounted,
  onBeforeUnmount,
  watch,
} from "vue";
import {
  Box,
  Compass,
  Scan,
  ChevronDown,
  MapPin,
  ChevronLeft,
  ChevronRight,
} from "lucide-vue-next";
import { api, type Site, type XYZ } from "./api";
import {
  parseActual,
  statuses,
  statusTextColor,
  txColor,
  focusColor,
  routeColors,
  toSite,
  type PlanMap,
  type Progress,
  type MapSite,
  type StationState,
  type MapStation,
} from "./mapModel";
import Viewport from "./Viewport.vue";
import { sceneRole } from "./joint";
import { movement, type Origin, type Target } from "./movement";

const props = defineProps<{
  planId?: string;
  // A joint queue follows its visit order and state, not a constituent Task.
  route?: PlanMap;
  guide?: boolean;
  compact?: boolean;
  hiddenGuide?: boolean;
  previous?: Origin;
  targets?: Target[];
  stationId?: string;
  runningId?: string;
  actual?: Record<string, string>;
  revision?: string | number;
  planning?: boolean;
  selectionLocked?: boolean;
  queue?: MapStation[];
}>();
const emit = defineEmits<{
  preview: [peeking: boolean];
  select: [station: MapStation];
  progress: [progress: Progress, coverage: PlanMap["coverage"]];
  layout: [stations: MapStation[]];
  transmitter: [code: string];
}>();
const loaded = shallowRef<PlanMap>();
const plan = computed(() => props.route ?? loaded.value);
const viewport = ref<InstanceType<typeof Viewport>>();
const displayed = ref(true),
  warning = ref(""),
  showPath = ref(false);
let alive = true,
  serial = 0,
  timer: number | undefined;
async function update() {
  if (!alive || !props.planId) return;
  clearTimeout(timer);
  const i = ++serial;
  try {
    const previous = plan.value;
    const patch = await api<PlanMap>(
      "plans/" +
        props.planId +
        "/map" +
        (previous ? "?after=" + previous.cursor : ""),
    );
    if (i !== serial || !alive) return;
    if (!previous || patch.cursor !== previous.cursor) {
      if (!previous) {
        emit("layout", patch.stations);
        emit("transmitter", patch.tx.code);
      }
      if (
        previous &&
        patch.active === previous.active &&
        patch.coverage.required === previous.coverage.required &&
        patch.coverage.completed === previous.coverage.completed &&
        JSON.stringify(patch.progress) === JSON.stringify(previous.progress)
      ) {
        // Unrelated Hub events advance the cursor, not this plan's geometry.
        previous.cursor = patch.cursor;
      } else {
        loaded.value = previous ? { ...previous, ...patch } : patch;
        emit("progress", patch.progress, patch.coverage);
      }
    }
    warning.value = "";
  } catch (e) {
    if (i === serial)
      warning.value = "地图状态更新失败 · " + (e as Error).message;
  } finally {
    if (i === serial && alive) timer = window.setTimeout(update, 3200);
  }
}
onMounted(update);
watch(() => [props.revision, props.runningId], update);
onBeforeUnmount(() => {
  alive = false;
  clearTimeout(timer);
});

const peek = ref<MapStation>();
watch(
  [() => props.stationId, () => props.hiddenGuide, () => props.compact],
  () => {
    peek.value = undefined;
    if (props.compact) displayed.value = true;
  },
);
const sequence = computed(() => props.queue ?? plan.value?.stations ?? []);
const current = computed(() =>
  (props.planning ? sequence.value : plan.value?.stations)?.find(
    (s) => s.station_id === props.stationId,
  ),
);
const selected = computed(
  () =>
    (peek.value &&
      sequence.value.find((s) => s.station_id === peek.value?.station_id)) ||
    current.value ||
    sequence.value[0],
);
const transmitter = computed(() => {
  const tx = selected.value?.tx ?? plan.value?.tx;
  return tx ? [tx] : [];
});
const previewing = computed(
  () => !!peek.value && peek.value.station_id === selected.value?.station_id,
);
watch(previewing, (visible) => emit("preview", visible));
const before = computed(() =>
  sequence.value
    .filter((s) => s.ordinal < (selected.value?.ordinal || 0))
    .at(-1),
);
const after = computed(() =>
  sequence.value.find((s) => s.ordinal > (selected.value?.ordinal || 0)),
);
function jump(station: MapStation | undefined) {
  if (!station || props.selectionLocked) return;
  if (props.planning) emit("select", station);
  else
    peek.value =
      station.station_id === current.value?.station_id ? undefined : station;
}
function state(station: MapStation): StationState {
  return props.runningId === station.station_id
    ? "running"
    : plan.value?.progress[station.ordinal] || "unvisited";
}
const states = computed(() => {
  const counts = {} as Partial<Record<StationState, number>>;
  for (const station of sequence.value) {
    const key = state(station);
    counts[key] = (counts[key] || 0) + 1;
  }
  return counts;
});
// Repeated visits and fixed references may share a marker. Keep distinct
// station ordinals and prefer unresolved visits when coloring a shared point.
const ranked: StationState[] = [
  "running",
  "pending",
  "retry",
  "unvisited",
  "accepted",
  "skipped",
];
const markers = computed(() => {
  const all = new Map<
    string,
    { site: MapSite; visits: MapStation[]; priority: number }
  >();
  for (const station of sequence.value) {
    const key = state(station);
    const priority = ranked.indexOf(key);
    for (const p of station.rx) {
      const id = p.location_id!;
      let entry = all.get(id);
      if (!entry) {
        entry = { site: { ...p }, visits: [], priority: Infinity };
        all.set(id, entry);
      }
      entry.visits.push(station);
      if (priority < entry.priority) {
        entry.site.tint = statuses[key].color;
        entry.priority = priority;
      }
    }
  }
  return all;
});
const points = computed(() =>
  Array.from(markers.value.values(), (e) => e.site),
);
function focus(site: Site) {
  const visits = markers.value.get(site.location_id!)?.visits;
  if (!visits) return;
  const now = visits.findIndex(
    (s) => s.station_id === selected.value?.station_id,
  );
  jump(visits[(now + 1) % visits.length]);
}
const labels = computed(() => {
  const s = selected.value;
  if (!plan.value || !s) return [];
  const measured = s === current.value ? props.actual : undefined;
  const tx = s.tx ?? plan.value.tx;
  const highlight =
    state(s) === "running" ? statuses.running.color : focusColor;
  return [
    toSite(tx, "BS · " + tx.code, txColor),
    ...s.rx.map((p) =>
      toSite(p, sceneRole(p.role) + " · " + p.code, highlight),
    ),
    ...[{ ...tx, role: "tx" }, ...s.rx].flatMap((p) => {
      const actual = parseActual(p, measured?.[p.role]);
      return actual === p
        ? []
        : [
            {
              ...toSite(
                actual,
                sceneRole(p.role) + " · 实测",
                "var(--map-measured)",
              ),
              dot: true,
            },
          ];
    }),
  ];
});
// Planned neighbours are hints. Never use them as a confirmed origin for
// metric directions after skipping a point, switching operators or reloading.
const neighbours = computed(() => {
  const s = selected.value;
  if (!props.guide || !s || !plan.value) return [];
  const currentPoints = [s.tx ?? plan.value.tx, ...s.rx];
  const previous =
    !previewing.value && props.previous && props.targets
      ? movement(props.targets, props.previous).flatMap((m) =>
          m.before ? [m.before] : [],
        )
      : [];
  const pins: { xyz_m: XYZ; code: string; kind: "previous" | "next" }[] = [];
  for (const kind of ["previous", "next"] as const) {
    const other = kind === "previous" ? before.value : after.value;
    const points =
      kind === "previous" && previous.length
        ? previous
        : other
          ? [other.tx ?? plan.value.tx, ...other.rx]
          : [];
    for (const p of points) {
      if (currentPoints.some((x) => x.xyz_m.every((n, i) => n === p.xyz_m[i])))
        continue;
      pins.push({ xyz_m: p.xyz_m, code: p.code, kind });
    }
  }
  return pins;
});
const path = computed(() => {
  if (!showPath.value || !plan.value) return [];
  const stations = sequence.value;
  return (stations[0]?.rx || []).map((r, i) => ({
    color: routeColors[i % routeColors.length],
    points: stations.flatMap((s) =>
      s.rx.filter((p) => p.role === r.role).map((p) => p.xyz_m),
    ),
  }));
});
</script>
<template>
  <div class="stationMap" :class="{ guided: guide }">
    <div v-if="!compact" class="mapHeading">
      <button
        type="button"
        :aria-expanded="displayed"
        @click="displayed = !displayed"
      >
        <MapPin />站次地图<ChevronDown :class="{ closed: !displayed }" />
      </button>
      <span
        v-if="selected"
        class="summary"
        :style="{ color: statusTextColor(state(selected)) }"
      >
        #{{ selected.ordinal }} · {{ statuses[state(selected)].title }}
      </span>
      <span class="grow"></span>
      <label v-if="displayed" class="inline"
        ><input type="checkbox" v-model="showPath" />移动路线</label
      >
    </div>
    <small v-if="warning" role="alert">{{ warning }}</small>
    <template v-if="plan && selected">
      <Viewport
        ref="viewport"
        external-controls
        :overhead="guide"
        :neighbours="neighbours"
        v-show="displayed"
        :scene="plan.scene"
        :tx="transmitter"
        :sites="points"
        :marked="selected.rx"
        :labels="labels"
        :paths="path"
        @focus="focus"
      />
      <div v-if="guide && displayed" class="stationKey nearby">
        <span v-if="neighbours.some((p) => p.kind === 'previous')"
          ><i class="originPin" />上一站</span
        >
        <span><i :style="{ background: focusColor }" />本站 UE</span>
        <span><i class="basePin" />BS</span>
        <span v-if="neighbours.some((p) => p.kind === 'next')"
          ><i class="nextPin" />下一站</span
        >
        <span class="grow" /><span>X 北 · Y 东</span>
      </div>
      <div v-else-if="displayed" class="stationKey">
        <span
          v-for="(v, k) in statuses"
          :key="k"
          v-show="
            states[k] ||
            k === 'unvisited' ||
            k === 'accepted' ||
            k === 'running'
          "
        >
          <i :style="{ background: v.color }"></i>{{ v.title }} ·
          {{ states[k] || 0 }}
        </span>
        <span><i :style="{ background: focusColor }"></i>选中</span>
      </div>
      <div v-show="displayed" class="mapNav">
        <button
          type="button"
          class="icon"
          title="查看前一站"
          :disabled="selectionLocked || !before"
          @click="jump(before)"
        >
          <ChevronLeft />
        </button>
        <b :title="queue ? '筛选后共 ' + sequence.length + ' 站' : undefined">
          {{ selected.ordinal }} / {{ plan.stations.length }}
        </b>
        <button
          type="button"
          class="icon"
          title="查看后一站"
          :disabled="selectionLocked || !after"
          @click="jump(after)"
        >
          <ChevronRight />
        </button>
        <div class="camera" role="group" aria-label="地图视角">
          <button
            type="button"
            aria-label="三维"
            :aria-pressed="!viewport?.top"
            :class="{ on: !viewport?.top }"
            @click="viewport?.fit(false)"
          >
            <Box /><span>三维</span>
          </button>
          <button
            type="button"
            aria-label="俯视"
            :aria-pressed="!!viewport?.top"
            :class="{ on: viewport?.top }"
            @click="viewport?.fit(true)"
          >
            <Compass /><span>俯视</span>
          </button>
          <button
            type="button"
            title="适应视图"
            aria-label="复原"
            @click="viewport?.fitCurrent()"
          >
            <Scan />
          </button>
        </div>
      </div>
      <div v-if="!planning && previewing" class="mapNav preview">
        <b>预览第 {{ selected.ordinal }} 站</b>
        <button type="button" class="link" @click="peek = undefined">
          回到当前站
        </button>
        <a
          class="launch"
          v-if="
            !route && plan.active && !runningId && state(selected) !== 'skipped'
          "
          :href="'#station/' + selected.station_id"
          >前往第 {{ selected.ordinal }} 站</a
        >
      </div>
    </template>
    <small v-else-if="!plan && !warning">读取点位与进度…</small>
  </div>
</template>
<style scoped>
.stationMap {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 10px;
  overflow: hidden;
  background: var(--panel);
}
.mapHeading,
.stationKey,
.mapNav {
  display: flex;
  align-items: center;
  gap: 7px 14px;
  flex-wrap: wrap;
  padding: 9px 14px;
}
.mapHeading > button {
  padding: 3px 0;
}
.mapHeading .closed {
  transform: rotate(-90deg);
}
.summary {
  font-weight: 600;
  font-size: 13px;
}
.stationMap small {
  padding: 8px 14px;
  color: var(--bad);
}
.stationMap .viewport {
  height: clamp(270px, 37vh, 420px);
  border-block: 1px solid var(--line);
}
.stationKey {
  color: var(--secondary);
  font-size: 12px;
  padding-bottom: 0;
}
.stationKey span {
  display: flex;
  gap: 6px;
  align-items: center;
}
.stationKey i {
  border-radius: 50%;
  width: 9px;
  height: 9px;
}
.mapNav {
  font-size: 13px;
  overflow-wrap: anywhere;
}
.mapNav button {
  padding: 5px;
}
.mapNav {
  container-type: inline-size;
  gap: 6px;
  padding-block: 6px;
}
.mapNav > b {
  font-variant-numeric: tabular-nums;
  text-align: center;
}
.camera {
  display: flex;
  background: var(--soft);
  border-radius: 9px;
  margin-left: auto;
}
.camera .on {
  background: var(--panel);
  color: var(--action);
  box-shadow: inset 0 0 0 1px var(--selection-edge);
}
.preview {
  border-top: 1px solid var(--line);
  color: var(--warm);
}
.preview .link {
  margin-left: auto;
}
.nearby {
  gap: 5px 10px;
}
.nearby .originPin {
  border: 2px solid var(--map-alt);
}
.nearby .nextPin {
  background: var(--map-pick);
  border-radius: 2px;
}
.nearby .basePin {
  background: var(--map-tx);
  border-radius: 1px;
  transform: rotate(45deg);
}
@container (max-width: 395px) {
  .camera button {
    gap: 3px;
    padding: 5px;
  }
  .camera button svg {
    width: 16px;
  }
  .camera button span {
    font-size: 12px;
  }
}
@container (max-width: 333px) {
  .camera button:has(span) svg {
    display: none;
  }
}
@container (max-width: 290px) {
  .mapNav > b {
    font-size: 11px;
    max-width: 48px;
  }
  .camera button,
  .mapNav > button {
    min-width: 36px !important;
    width: 36px;
    padding-inline: 2px;
  }
}
@media (max-width: 550px) {
  .mapHeading,
  .stationKey,
  .mapNav {
    gap: 4px 6px;
    padding-inline: 10px;
  }
  .mapHeading {
    font-size: 13px;
  }
  .stationMap .viewport {
    height: 245px;
  }
  .mapNav button {
    min-height: 40px;
    min-width: 40px;
  }
  .guided .mapHeading,
  .guided .stationKey {
    padding-block: 3px;
  }
  .guided .viewport {
    height: clamp(165px, 26svh, 245px);
  }
}
</style>
