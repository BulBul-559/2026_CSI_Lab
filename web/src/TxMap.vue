<script setup lang="ts">
import { computed, ref } from "vue";
import type { Scene, Site } from "./api";
import { txColor, toSite } from "./mapModel";
import Viewport from "./Viewport.vue";

const props = defineProps<{ scene: Scene; tx: Site[] }>();
const selected = defineModel<string[]>({ required: true });
const last = ref<Site>();
const ids = computed(() => new Set(selected.value));
const points = computed(() =>
  props.tx.map((site) => ({
    ...site,
    tint: ids.value.has(site.tx_site_id!) ? txColor : "var(--map-inactive)",
  })),
);
function toggle(p: Site) {
  last.value = p;
  const key = p.tx_site_id!;
  const next = new Set(selected.value);
  if (next.has(key)) next.delete(key);
  else next.add(key);
  selected.value = props.tx
    .map((s) => s.tx_site_id!)
    .filter((id) => next.has(id));
}
</script>
<template>
  <div class="txMap">
    <Viewport
      :scene="scene"
      :tx="points"
      :labels="last ? [toSite(last, last.code, txColor)] : []"
      @focus="toggle"
    />
    <div>
      <span>BS 基站点 · {{ selected.length }} / {{ tx.length }}</span>
      <small>在图上点选橙色菱形可取消选择，点选灰色菱形可加入。</small>
    </div>
  </div>
</template>
<style scoped>
.txMap {
  min-width: 0;
  border: 1px solid var(--line);
  border-radius: 10px;
  overflow: hidden;
}
.txMap .viewport {
  height: clamp(255px, 38vh, 390px);
}
.txMap > div:last-child {
  display: flex;
  align-items: center;
  gap: 8px 20px;
  flex-wrap: wrap;
  padding: 10px 14px;
}
.txMap span {
  font-weight: 600;
  color: var(--map-tx);
  font-size: 13px;
}
</style>
