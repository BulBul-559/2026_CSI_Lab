<script setup lang="ts">
import {
  computed,
  ref,
  onMounted,
  onActivated,
  onDeactivated,
  nextTick,
  watch,
} from "vue";
import {
  Box,
  Compass,
  Scan,
  MapPin,
  RadioTower,
  Grid2X2,
  Route,
  MousePointer2,
  Ruler,
  Plus,
  ClipboardList,
} from "lucide-vue-next";
import { action, busy, type Site, type Scene } from "./api";
import { usePlannedSites, type Role } from "./usePlannedSites";
import { focusColor, txColor } from "./mapModel";
import Viewport from "./Viewport.vue";
import SiteList from "./SiteList.vue";
import PickQueue from "./PickQueue.vue";

const props = defineProps<{ scene: Scene; jobId?: string; locked?: boolean }>();
const root = props.jobId
  ? "jobs/" + props.jobId + "/"
  : "scenes/" + props.scene.scene_version_id + "/";
const sets = {
  rx: usePlannedSites(root, "rx"),
  tx: usePlannedSites(root, "tx"),
};
let loadingPoints: Promise<void> | undefined;
defineExpose({
  async snapshot() {
    await loadingPoints;
    if (!sets.tx.fingerprint() || !sets.rx.fingerprint())
      throw Error("未能读取完整点位，请刷新后再锁定。");
    return {
      tx_hash: sets.tx.fingerprint(),
      rx_hash: sets.rx.fingerprint(),
      tx: sets.tx.saved.length,
      rx: sets.rx.saved.length,
      drafts: sets.rx.draft.length + sets.tx.draft.length,
    };
  },
});
const target = ref<Role>("rx");
const model = computed(() => sets[target.value]);
const picker = computed(() => model.value.picker);
const view = ref<InstanceType<typeof Viewport>>();
const modes = [
  ["grid", "网格", Grid2X2],
  ["polyline", "轨迹", Route],
  ["manual", "单点", MousePointer2],
  ["csv", "导入", ClipboardList],
  ["measure", "测距", Ruler],
] as const;

const levels = computed(() =>
  Array.from(
    new Set(
      [...sets.rx.saved, ...sets.tx.saved, ...model.value.draft]
        .map((p) => p.xyz_m[2])
        .filter(Number.isFinite),
    ),
  ).sort((a, b) => a - b),
);
function filter(points: Site[]) {
  const z = model.value.z;
  return z === "" ? points : points.filter((p) => p.xyz_m[2] === Number(z));
}
const savedRx = computed(() => filter(sets.rx.saved));
const savedTx = computed(() => filter(sets.tx.saved));
const drafts = computed(() => filter(model.value.draft));
const marked = computed(() => filter(model.value.marked));
const route = computed(() => {
  const m = model.value;
  if (!m.showRoute || m.tab !== "saved" || m.filtered.length < 2) return;
  const color = m.role === "rx" ? focusColor : txColor;
  return {
    lines: [{ points: m.filtered.map((site) => site.xyz_m), color }],
    labels: [
      { xyz_m: m.filtered[0].xyz_m, text: "起 · " + m.filtered[0].code, color },
      {
        xyz_m: m.filtered.at(-1)!.xyz_m,
        text: "止 · " + m.filtered.at(-1)!.code,
        color,
      },
    ],
  };
});
watch(target, () => view.value?.fitCurrent(), { flush: "post" });
watch(levels, () => {
  if (model.value.z !== "" && !levels.value.includes(Number(model.value.z)))
    model.value.z = "";
});

async function refresh(fit = false) {
  try {
    await Promise.all([sets.rx.load(), sets.tx.load()]);
    await nextTick();
    if (fit) view.value?.fit();
  } catch (e) {
    model.value.warning = (e as Error).message;
  }
}
onMounted(() => {
  loadingPoints = refresh(true);
});
let inactive = false;
onDeactivated(() => {
  inactive = true;
});
onActivated(() => {
  if (inactive) {
    inactive = false;
    loadingPoints = refresh();
  }
});
function focus(site: Site) {
  const z = model.value.z;
  if (site.tx_site_id) target.value = "tx";
  else if (site.location_id) target.value = "rx";
  if (!filter([site]).length) model.value.z = z;
  model.value.focus(site);
}
function preview() {
  action(async () => {
    await model.value.preview();
    await nextTick();
    view.value?.fit(true);
  });
}
async function readCsv(event: Event) {
  const file = (event.target as HTMLInputElement).files?.[0],
    state = picker.value;
  if (file) state.csv = await file.text();
}
</script>
<template>
  <div class="workspace">
    <aside class="panel inputs">
      <div class="row">
        <h2>点位规划</h2>
        <span class="grow" /><small>米 · m</small>
      </div>
      <div class="switch">
        <button
          :class="{ on: target === 'rx' }"
          :disabled="busy"
          @click="target = 'rx'"
        >
          <MapPin />UE 终端点<i
            v-if="sets.rx.draft.length"
            title="有未保存的 UE 终端点"
            aria-hidden="true"
          />
        </button>
        <button
          :class="{ on: target === 'tx' }"
          :disabled="busy"
          @click="target = 'tx'"
        >
          <RadioTower />BS 基站点<i
            v-if="sets.tx.draft.length"
            title="有未保存的 BS 基站点"
            aria-hidden="true"
          />
        </button>
      </div>
      <template v-if="locked">
        <div class="stamp">点位已锁定 · 仅浏览</div>
        <p>本 Job 已进入采集计划。需要调整点位时，请新建 Job 并复制点位。</p>
        <small>可在清单中定位，或在图中切换高度、查看点序。</small>
      </template>
      <template v-else
        ><div class="modes">
          <button
            v-for="[id, name, icon] in modes"
            :key="id"
            :class="{ on: picker.mode === id }"
            @click="picker.mode = id"
          >
            <component :is="icon" />{{ name }}
          </button>
        </div>
        <label v-if="picker.mode !== 'csv'"
          >拾取方式
          <select v-model="picker.surface">
            <option :value="false">指定高度平面</option>
            <option :value="true">模型表面</option>
          </select>
        </label>
        <label v-if="!picker.surface && picker.mode !== 'csv'"
          >拾取高度 Z (m)
          <input type="number" step=".1" v-model.number="picker.height" />
        </label>
        <template v-if="picker.mode === 'grid' || picker.mode === 'manual'">
          <div class="trio axes">
            <span>X · 北</span><span>Y · 东</span><span>Z · 上</span>
          </div>
          <template v-if="picker.mode === 'grid'">
            <div
              v-for="(coords, k) in [...picker.corners, picker.step]"
              :key="k"
            >
              <button v-if="k < 2" class="link" @click="picker.corner = k">
                {{ k === 0 ? "角点 A" : "角点 B"
                }}<small v-if="picker.corner === k"> · 点击图中选取</small>
              </button>
              <small v-else>步长</small>
              <div class="trio">
                <input
                  v-for="(_, i) in coords"
                  :key="i"
                  :aria-label="'坐标' + k + i"
                  type="number"
                  step="any"
                  v-model.number="coords[i]"
                />
              </div>
            </div>
          </template>
          <div v-else class="trio">
            <input
              v-for="(_, i) in picker.point"
              :key="i"
              :aria-label="'单点' + 'XYZ'[i]"
              type="number"
              step="any"
              v-model.number="picker.point[i]"
            />
          </div>
        </template>
        <template
          v-if="picker.mode === 'measure' || picker.mode === 'polyline'"
        >
          <PickQueue
            :key="target + picker.mode"
            :points="model.queue"
            :measure="picker.mode === 'measure'"
          />
          <label v-if="picker.mode === 'polyline'"
            >沿路径步长
            <input type="number" v-model.number="picker.pathStep" step=".1" />
          </label>
        </template>
        <template v-if="picker.mode === 'csv'">
          <label
            >点列 CSV<input
              :key="target"
              type="file"
              accept=".csv"
              @change="readCsv"
          /></label>
          <textarea aria-label="CSV 内容" v-model="picker.csv" rows="6" />
          <label
            >单位<select v-model="picker.unit">
              <option>m</option>
              <option>cm</option>
              <option>mm</option>
            </select></label
          >
        </template>
        <template v-if="picker.mode !== 'measure'">
          <label v-if="model.draft.length" class="append">
            <input type="checkbox" v-model="picker.append" />追加到现有预览
          </label>
          <button class="primary" :disabled="busy" @click="preview">
            <Plus />预览{{ model.name }}点列
          </button>
        </template>
      </template>
      <p v-if="model.warning">{{ model.warning }}</p>
    </aside>
    <div class="visual">
      <div class="viewBar">
        <div class="switch">
          <button :class="{ on: !view?.top }" @click="view?.fit(false)">
            <Box />三维
          </button>
          <button :class="{ on: view?.top }" @click="view?.fit(true)">
            <Compass />俯视
          </button>
        </div>
        <button
          title="适应视图"
          aria-label="适应视图"
          @click="view?.fitCurrent()"
        >
          <Scan />
        </button>
        <span class="axes">X 北 · Y 东 · Z 上 (m)</span>
      </div>
      <Viewport
        external-controls
        ref="view"
        :scene="scene"
        :sites="savedRx"
        :tx="savedTx"
        :draft="drafts"
        :selected="model.selected"
        :picks="model.picks"
        :pick-names="
          picker.mode === 'grid'
            ? ['A', 'B'].filter(
                (_, i) =>
                  picker.cornerPicked[i] &&
                  picker.corners[i].every(Number.isFinite),
              )
            : undefined
        "
        :marked="marked"
        :paths="route?.lines"
        :labels="route?.labels"
        :height="picker.height"
        :surface="picker.surface"
        :mode="locked ? 'inspect' : picker.mode"
        @pick="!locked && model.pick($event)"
        @focus="focus"
      />
      <footer class="row">
        <div class="legend">
          <span
            ><i />UE <b>{{ sets.rx.saved.length }}</b></span
          >
          <span
            ><i />BS <b>{{ sets.tx.saved.length }}</b></span
          >
          <span v-if="!locked"
            ><i />待保存 <b>{{ drafts.length }}</b></span
          >
        </div>
        <span class="grow" />
        <label
          v-if="model.tab === 'saved' && model.filtered.length > 1"
          class="append"
        >
          <input type="checkbox" v-model="model.showRoute" />显示{{
            model.name
          }}点顺序
        </label>
        <select v-model="model.z" aria-label="高度分层" @change="model.reset()">
          <option value="">全部高度</option>
          <option v-for="l in levels" :key="l" :value="String(l)">
            Z {{ l }} m
          </option>
        </select>
      </footer>
    </div>
    <SiteList :key="target" :model="model" :locked="locked" />
  </div>
</template>
<style scoped>
.switch button {
  padding-inline: 5px;
  gap: 5px;
}
.switch i {
  width: 6px;
  height: 6px;
  border-radius: 50%;
  background: var(--map-alt);
}
.append {
  display: flex;
  align-items: center;
  font-weight: 400;
  color: var(--muted);
}
.append input {
  margin: 0;
  accent-color: var(--accent);
}
.viewBar {
  display: flex;
  align-items: center;
  gap: 4px;
  padding: 4px 12px;
  background: var(--panel);
  border-bottom: 1px solid var(--line);
}
.axes {
  margin-left: auto;
}
.legend {
  display: flex;
  gap: 12px;
  padding: 0;
  align-items: center;
}
footer {
  flex-wrap: wrap;
  gap: 6px;
}
@media (max-width: 850px) {
  .visual {
    height: auto;
  }
  .visual .viewport {
    flex: none;
    height: clamp(180px, 33svh, 360px);
  }
  .viewBar,
  footer {
    padding: 4px 10px;
    font-size: 12px;
  }
  .viewBar .switch {
    padding: 2px;
  }
  .viewBar button,
  footer select {
    padding-inline: 6px;
    min-height: 36px;
  }
  .legend,
  .legend span {
    gap: 5px;
  }
  footer b {
    font-size: 13px;
  }
  footer select {
    max-width: 32vw;
    font-size: 12px;
  }
  .append {
    order: 1;
    width: 100%;
  }
  .axes {
    font-size: 11px;
  }
}
</style>
