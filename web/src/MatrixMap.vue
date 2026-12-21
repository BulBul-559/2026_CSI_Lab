<script setup lang="ts">
import { ref, computed, watch } from "vue";
import type { Scene, Site } from "./api";
import type { Link } from "./planning";
import { routeColors, txColor, toSite } from "./mapModel";
import Viewport from "./Viewport.vue";

const props = defineProps<{
  scene: Scene;
  tx: Site[];
  sites: Site[];
  receivers: Link[];
}>();
const paths = defineModel<Record<string, string>>("paths", { required: true });
const focused = ref<Site>();
const lookup = new Map(props.sites.map((p) => [p.code, p]));
const routes = computed(() =>
  props.receivers.map((r, i) => {
    const color = routeColors[i % routeColors.length];
    const places = (paths.value[r.role] || "")
      .split(/\r?\n/)
      .map((line) => lookup.get(line.trim()))
      .filter((p): p is Site => !!p);
    const points = places.map((p) => p.xyz_m);
    return { color, places, points, role: r.role };
  }),
);
const points = computed(() => {
  const palette = new Map<string, string>();
  for (const r of routes.value)
    for (const p of r.places) palette.set(p.code, r.color);
  return props.sites.map((p) => ({
    ...p,
    tint: palette.get(p.code) || "var(--map-inactive)",
  }));
});
const labels = computed(() => {
  const tags =
    props.tx.length <= 6 ? props.tx.map((p) => toSite(p, p.code, txColor)) : [];
  const p = focused.value;
  if (p && !p.tx_site_id) tags.push(toSite(p, p.code, "var(--map-pick)"));
  return tags;
});
watch(
  () => props.receivers,
  () => (focused.value = undefined),
);
function assign(r: Link) {
  if (!focused.value) return;
  const next = { ...paths.value };
  next[r.role] =
    r.movement === "fixed"
      ? focused.value.code
      : [next[r.role].trim(), focused.value.code].filter(Boolean).join("\n");
  paths.value = next;
}
</script>
<template>
  <div class="matrixMap">
    <Viewport
      :scene="scene"
      :tx="tx"
      :sites="points"
      :paths="routes"
      :selected="focused"
      :labels="labels"
      @focus="focused = $event"
    />
    <div class="routeKeys">
      <b :style="{ color: txColor }">{{ tx.length }} 个 BS 基站点</b>
      <b v-for="r in routes" :key="r.role" :style="{ color: r.color }"
        >UE {{ r.role }} · {{ r.points.length }} 个点</b
      >
      <small v-if="!focused">点选 UE 终端点可调整布置</small>
    </div>
    <div v-if="focused" class="routeKeys">
      <b>{{ focused.code }}</b> <small>{{ focused.xyz_m.join(" / ") }} m</small>
      <template v-if="focused.location_id">
        <button
          v-for="r in receivers"
          type="button"
          :key="r.role"
          class="outline"
          @click="assign(r)"
        >
          {{
            r.movement === "fixed"
              ? "设为 UE " + r.role + " 固定点"
              : "追加至 UE " + r.role + " 点列"
          }}
        </button>
      </template>
    </div>
  </div>
</template>
<style scoped>
.matrixMap {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 10px;
  overflow: hidden;
}
.matrixMap .viewport {
  height: clamp(245px, 38vh, 375px);
}
.routeKeys {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  border-top: 1px solid var(--line);
  padding: 10px 12px;
  gap: 8px 18px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
</style>
