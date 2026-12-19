<script setup lang="ts">
import { ref, computed, onMounted, nextTick } from "vue";
import {
  MapPin,
  RadioTower,
  Grid2X2,
  Route,
  MousePointer2,
  Ruler,
  List,
  Plus,
  Trash2,
  Save,
  Undo2,
  ClipboardList,
} from "lucide-vue-next";
import {
  api,
  allPages,
  action,
  busy,
  type Scene,
  type Site,
  type XYZ,
} from "./api";
import Viewport from "./Viewport.vue";
const props = defineProps<{ scene: Scene }>();
const root = "scenes/" + props.scene.scene_version_id + "/";
const rx = ref<Site[]>([]),
  tx = ref<Site[]>([]),
  draft = ref<Site[]>([]);
const selected = ref<Site>(),
  view = ref<InstanceType<typeof Viewport>>();
const height = ref(1.2),
  surface = ref(false),
  mode = ref("grid"),
  target = ref("rx");
const modes = [
  ["grid", "网格", Grid2X2],
  ["polyline", "轨迹", Route],
  ["manual", "单点", MousePointer2],
  ["csv", "导入", ClipboardList],
  ["measure", "测距", Ruler],
] as const;
const a = ref<XYZ>([1, 3, 1.2]),
  b = ref<XYZ>([4, 5, 1.2]),
  step = ref<XYZ>([1, 1, 0.5]);
const clicks = ref<XYZ[]>([]),
  pathStep = ref(0.5),
  point = ref<XYZ>([0, 0, 1.2]),
  corner = ref(0);
const csv = ref("code,x,y,z\n"),
  unit = ref("m"),
  warning = ref("");
const z = ref(""),
  page = ref(0),
  tab = ref("saved");
const template = ref("");
const all = computed(() => [...rx.value, ...tx.value]);
const levels = computed(() =>
  Array.from(
    new Set([...all.value, ...draft.value].map((s) => s.xyz_m[2])),
  ).sort((x, y) => x - y),
);
const filter = (list: Site[]) =>
  z.value === "" ? list : list.filter((s) => s.xyz_m[2] === Number(z.value));
const shown = computed(() =>
  filter(tab.value === "draft" ? draft.value : all.value),
);
const pageCount = computed(() =>
  Math.max(1, Math.ceil(shown.value.length / 30)),
);
const segment = computed(() =>
  shown.value.slice(page.value * 30, (page.value + 1) * 30),
);
const distance = computed(() =>
  clicks.value.length !== 2
    ? "—"
    : Math.hypot(
        ...clicks.value[1].map((v, i) => v - clicks.value[0][i]),
      ).toFixed(3) + " m",
);
const position = (p: XYZ) =>
  p.map((x) => (Number.isFinite(x) ? x.toFixed(2) : "—")).join("  /  ");
async function load() {
  const values = await Promise.all([
    allPages<Site>(root + "locations"),
    allPages<Site>(root + "tx-sites"),
  ]);
  rx.value = values[0];
  tx.value = values[1];
  await nextTick();
  view.value?.fit();
}
onMounted(() => load().catch((e) => (warning.value = e.message)));
function pick(p: XYZ) {
  if (mode.value === "grid") {
    if (!corner.value) a.value = p;
    else b.value = p;
    corner.value = 1 - corner.value;
  } else if (mode.value === "manual") {
    point.value = p;
  } else if (mode.value === "polyline" || mode.value === "measure") {
    if (mode.value === "measure" && clicks.value.length === 2)
      clicks.value = [];
    clicks.value.push(p);
  }
}
function focus(p: Site) {
  selected.value = p;
  tab.value = p.location_id || p.tx_site_id ? "saved" : "draft";
  const index = shown.value.indexOf(p);
  if (index >= 0) page.value = Math.floor(index / 30);
}
function switchTab(next: string) {
  tab.value = next;
  page.value = 0;
  selected.value = undefined;
}
function preview() {
  action(async () => {
    const input =
      mode.value === "grid"
        ? {
            kind: "grid",
            corner_a_m: a.value,
            corner_b_m: b.value,
            step_xyz_m: step.value.map((v) =>
              v == null || String(v) === "" ? null : v,
            ),
          }
        : mode.value === "polyline"
          ? {
              kind: "polyline",
              vertices_m: clicks.value,
              step_m: pathStep.value,
            }
          : mode.value === "csv"
            ? { kind: "csv", unit: unit.value, content: csv.value }
            : { kind: "points", points: [{ code: "P", xyz_m: point.value }] };
    const result = await api(root + "plan-preview", input);
    const existing = target.value === "rx" ? rx.value : tx.value;
    const names = new Set(existing.map((p) => p.code));
    let n = existing.length;
    draft.value = result.points.map((p: Site) => {
      let code = p.code;
      if (mode.value !== "csv") {
        do {
          code =
            (target.value === "rx" ? "R" : "T") + String(++n).padStart(3, "0");
        } while (names.has(code));
      }
      return {
        code,
        xyz_m: p.xyz_m,
        reference: "天线中心",
        note: p.note || "",
      };
    });
    template.value = target.value;
    warning.value = result.warnings.length
      ? "含重复访问，请按位置去重后保存，在计划中安排复访。"
      : "";
    switchTab("draft");
    z.value = "";
    await nextTick();
    view.value?.fit(true);
  });
}
function save() {
  action(async () => {
    if (!draft.value.length) return;
    const route = template.value === "tx" ? "tx-sites" : "locations";
    await api(root + route, { items: draft.value });
    draft.value = [];
    warning.value = "";
    switchTab("saved");
    await load();
  });
}
async function readCsv(e: Event) {
  const f = (e.target as HTMLInputElement).files?.[0];
  if (f) csv.value = await f.text();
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
        <button :class="{ on: target === 'rx' }" @click="target = 'rx'">
          <MapPin />接收点</button
        ><button :class="{ on: target === 'tx' }" @click="target = 'tx'">
          <RadioTower />发射点
        </button>
      </div>
      <div class="modes">
        <button
          v-for="[id, name, icon] in modes"
          :key="id"
          :class="{ on: mode === id }"
          @click="
            mode = id;
            clicks = [];
            corner = 0;
          "
        >
          <component :is="icon" />{{ name }}
        </button>
      </div>
      <label
        >拾取方式<select v-model="surface">
          <option :value="false">指定高度平面</option>
          <option :value="true">模型表面</option>
        </select></label
      >
      <label v-if="!surface"
        >拾取高度 Z (m)<input type="number" step=".1" v-model.number="height"
      /></label>
      <template v-if="mode === 'grid' || mode === 'manual'">
        <div class="trio axes">
          <span>X · 北</span><span>Y · 东</span><span>Z · 上</span>
        </div>
        <template v-if="mode === 'grid'">
          <div v-for="(coords, k) in [a, b, step]" :key="k">
            <button v-if="k < 2" class="link" @click="corner = k">
              {{ k === 0 ? "角点 A" : "角点 B"
              }}<small v-if="corner === k"> · 点击图中选取</small></button
            ><small v-else>步长</small>
            <div class="trio">
              <input
                v-for="(_, i) in coords"
                :key="i"
                :aria-label="'坐标' + k + i"
                type="number"
                step="any"
                v-model.number="coords[i]"
              />
            </div></div
        ></template>
        <div v-else class="trio">
          <input
            v-for="(_, i) in point"
            :key="i"
            type="number"
            step="any"
            v-model.number="point[i]"
            :aria-label="'单点' + 'XYZ'[i]"
          />
        </div>
      </template>
      <template v-if="mode === 'polyline' || mode === 'measure'">
        <p>在图中点击{{ mode === "measure" ? "两个位置" : "折线顶点" }}。</p>
        <small v-for="(p, i) in clicks" :key="i"
          >{{ i + 1 }} · {{ position(p) }}</small
        >
        <button class="outline" v-if="clicks.length" @click="clicks.pop()">
          <Undo2 />撤销末点
        </button>
        <label v-if="mode === 'polyline'"
          >沿路径步长<input type="number" v-model.number="pathStep" step=".1"
        /></label>
        <h2 v-else>距离 {{ distance }}</h2>
      </template>
      <template v-if="mode === 'csv'">
        <label
          >点列 CSV<input type="file" accept=".csv" @change="readCsv" /></label
        ><textarea v-model="csv" rows="6" />
        <label
          >单位<select v-model="unit">
            <option>m</option>
            <option>cm</option>
            <option>mm</option>
          </select></label
        >
      </template>
      <button
        v-if="mode !== 'measure'"
        class="primary"
        :disabled="busy"
        @click="preview"
      >
        <Plus />预览{{ target === "rx" ? "接收" : "发射" }}点列
      </button>
      <p v-if="warning">{{ warning }}</p>
    </aside>
    <div class="visual">
      <Viewport
        ref="view"
        :scene="scene"
        :sites="filter(rx)"
        :tx="filter(tx)"
        :draft="filter(draft)"
        :selected="selected"
        :height="height"
        :surface="surface"
        :mode="mode"
        @pick="pick"
        @focus="focus"
      />
      <footer class="row">
        <b>{{ rx.length }}</b> 接收点 <b>{{ tx.length }}</b> 发射点<span
          class="grow"
        /><select
          v-model="z"
          aria-label="高度分层"
          @change="
            page = 0;
            selected = undefined;
          "
        >
          <option value="">全部高度</option>
          <option v-for="l in levels" :key="l" :value="String(l)">
            Z {{ l }} m
          </option>
        </select>
      </footer>
    </div>
    <aside class="panel records">
      <div class="row">
        <List />
        <h2>位置清单</h2>
      </div>
      <div class="switch">
        <button :class="{ on: tab === 'saved' }" @click="switchTab('saved')">
          已保存 {{ all.length }}</button
        ><button :class="{ on: tab === 'draft' }" @click="switchTab('draft')">
          预览 {{ draft.length }}
        </button>
      </div>
      <div class="siteList">
        <div v-if="!segment.length" class="muted">暂无点位</div>
        <button
          v-for="(p, i) in segment"
          :key="i"
          :class="{ on: selected === p }"
          @click="focus(p)"
        >
          <b>{{ p.code }}</b><small>{{ position(p.xyz_m) }}</small>
        </button>
      </div>
      <div class="row pager" v-if="pageCount > 1">
        <button :disabled="page === 0" @click="page--">上一页</button
        >{{ page + 1 }} / {{ pageCount
        }}<button :disabled="page + 1 >= pageCount" @click="page++">
          下一页
        </button>
      </div>
      <template v-if="selected && tab === 'draft'">
        <div class="row">
          <input aria-label="点名" v-model="selected.code" /><button
            title="移除预览点"
            @click="
              draft.splice(draft.indexOf(selected), 1);
              selected = undefined;
              page = 0;
            "
          >
            <Trash2 />
          </button>
        </div>
        <div class="trio">
          <input
            v-for="(_, i) in selected.xyz_m"
            :key="i"
            v-model.number="selected.xyz_m[i]"
            :aria-label="'预览点' + 'XYZ'[i]"
            type="number"
            step="any"
          />
        </div>
      </template>
      <button
        class="primary"
        v-if="draft.length"
        @click="save"
        :disabled="busy"
      >
        <Save />保存 {{ draft.length }} 个{{
          template === "tx" ? "发射" : "接收"
        }}点
      </button>
    </aside>
  </div>
</template>
