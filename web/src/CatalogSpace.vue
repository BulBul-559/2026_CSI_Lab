<script setup lang="ts">
import { computed, ref, watch, shallowRef } from "vue";
import { api, type Scene, type Site } from "./api";
import {
  type RecordItem,
  numberText,
  statuses,
  stamp,
  publicationText,
  publishedTemplate,
} from "./catalog";
import { toSite, txColor } from "./mapModel";
import Viewport from "./Viewport.vue";
const props = defineProps<{
  item: RecordItem;
  filters: Record<string, unknown>;
}>();
const emit = defineEmits<{
  play: [record: RecordItem];
  locate: [record: RecordItem];
}>();
type History = Pick<
  RecordItem,
  | "id"
  | "package_id"
  | "station_id"
  | "ordinal"
  | "session_id"
  | "run_id"
  | "status"
  | "rssi"
  | "snr"
  | "corr"
  | "triggered_at"
  | "review_revision"
  | "review_id"
  | "template"
  | "publications"
  | "algorithm"
> & { reference: number | null; first_packet: number; packet_count: number };
type Coord = { code: string; x: number; y: number; z: number };
type Point = Coord & {
  location_id: string;
  ordinal: number;
  history: History[];
};
type Data = { scope: RecordItem; tx: Coord; points: Point[] };
const measures = {
  coverage: [
    "完成度",
    "未通过 / 已通过",
    "同一位置的计划站次全部通过才记为完成。",
  ],
  rssi: ["RSSI", "dBm", "所选质检窗口的接收强度中位数。"],
  snr: ["估计 SNR", "dB", "保存的 RSSI 中位数减噪声底中位数。"],
  corr: [
    "相关性",
    "P05",
    "质检窗口内与参考包的归一化复内积模，取第 5 百分位。",
  ],
  count: ["复采次数", "次", "同站筛选命中次数减一，多个站次分别计算后相加。"],
  loss: ["丢包率", "%", "未记录可靠发射总数，未配对率不能代替丢包率。"],
  delay: ["时延扩展", "ns", "没有统一 PDP 口径，暂无指标。"],
} as const;
type Metric = keyof typeof measures;
const chosen = ref<Metric>("coverage"),
  record = ref(""),
  location = ref(""),
  message = ref("");
const scene = shallowRef<Scene>(),
  data = shallowRef<Data>();
let version = 0;
watch(
  () => [props.item.id, props.filters],
  async () => {
    const rev = ++version;
    data.value = undefined;
    scene.value = undefined;
    message.value = "";
    try {
      const [result, current] = await Promise.all([
        api<Data>("catalog/space", {
          filters: props.filters,
          item_id: props.item.id,
        }),
        api<Scene>("scenes/" + props.item.scene_version_id),
      ]);
      if (rev !== version) return;
      scene.value = current;
      data.value = result;
      location.value = result.scope.location_id;
      record.value = "";
    } catch (e) {
      if (rev === version) message.value = (e as Error).message;
    }
  },
  { immediate: true },
);
function asSite(p: Coord): Site {
  return { code: p.code, xyz_m: [p.x, p.y, p.z], reference: "" };
}
const tx = computed(() =>
  data.value
    ? { ...asSite(data.value.tx), tx_site_id: data.value.scope.tx_site_id }
    : undefined,
);
const groups = computed(() => {
  const groups = new Map<string, Point[]>();
  for (const p of data.value?.points || []) {
    if (!groups.has(p.location_id)) groups.set(p.location_id, []);
    groups.get(p.location_id)!.push(p);
  }
  return [...groups.values()].map((parts) => {
    const p = parts[0],
      history = parts
        .flatMap((x) => x.history)
        .sort((a, b) => b.triggered_at - a.triggered_at);
    const latest = history.find((x) => x.status === "accepted");
    return {
      ...asSite(p),
      location_id: p.location_id,
      history,
      latest,
      coverage: history.length
        ? parts.filter((x) => x.history.some((h) => h.status === "accepted"))
            .length / parts.length
        : null,
      count: history.length
        ? parts.reduce((n, x) => n + Math.max(0, x.history.length - 1), 0)
        : null,
    };
  });
});
const active = computed(() =>
  groups.value.find((p) => p.location_id === location.value),
);
const selected = computed(
  () =>
    active.value?.history.find((h) => h.id === record.value) ||
    active.value?.latest,
);
function choose(key?: string) {
  if (key) {
    location.value = key;
    record.value = "";
  }
}
function showSource() {
  if (!data.value) return;
  location.value = data.value.scope.location_id;
  record.value = data.value.scope.id;
}
const values = computed(() =>
  groups.value.map((p) => {
    const m = chosen.value;
    if (m === "loss" || m === "delay") return null;
    if (m === "coverage" || m === "count") return p[m];
    const row = p === active.value ? selected.value : p.latest;
    return row?.[m] ?? null;
  }),
);
const range = computed(() => {
  const v = values.value.filter((x): x is number => x != null);
  return chosen.value === "coverage" || chosen.value === "corr"
    ? [0, 1]
    : v.length
      ? [Math.min(...v), Math.max(...v)]
      : null;
});
const scale = ["#5088c8", "#2d9eae", "#53b590", "#b5b34b", "#db782f"];
const points = computed(() =>
  groups.value.map((p, i) => {
    const v = values.value[i],
      r = range.value;
    const tint =
      v == null || !r
        ? "var(--map-inactive)"
        : scale[
            r[0] === r[1]
              ? 2
              : Math.round(
                  4 * Math.max(0, Math.min(1, (v - r[0]) / (r[1] - r[0]))),
                )
          ];
    return { ...p, tint };
  }),
);
const labels = computed(() => [
  ...(tx.value ? [toSite(tx.value, "BS · " + tx.value.code, txColor)] : []),
  ...(active.value
    ? [toSite(active.value, active.value.code, "var(--map-pick)")]
    : []),
]);
function row(h: History): RecordItem {
  return {
    ...props.item,
    ...h,
    location_id: location.value,
    location_code: active.value!.code,
  };
}
</script>
<template>
  <p v-if="!data || !scene">{{ message || "正在读取计划与已保存指标…" }}</p>
  <div v-else class="space">
    <div class="row">
      <b
        >{{ item.project_name }} · 场景 V{{ item.scene_revision }} /
        {{ item.job_name }} / {{ item.task_name || item.tx_code }} · 计划 V{{
          item.revision
        }}</b
      >
      <span
        >{{ item.direction === "UL" ? "上行" : "下行" }} · BS
        {{ item.tx_code }} · UE {{ item.role }} · CH {{ item.channel }} ·
        {{ item.phy }} · {{ item.ltf }} · Z {{ item.z }} m</span
      >
      <span class="grow" /><select aria-label="空间指标" v-model="chosen">
        <option v-for="([name], key) in measures" :value="key" :key="key">
          {{ name }}
        </option>
      </select>
    </div>
    <div class="split">
      <section>
        <Viewport
          :scene="scene"
          :sites="points"
          :selected="active"
          :tx="tx ? [tx] : []"
          :labels="labels"
          @focus="choose($event.location_id)"
        />
        <div class="row legend">
          <template v-if="range && values.some((v) => v != null)"
            >{{ range[0]
            }}<i
              :style="{
                background: 'linear-gradient(to right,' + scale.join(',') + ')',
              }"
            />{{ range[1] }} {{ measures[chosen][1] }}</template
          >
          <b v-else>暂无指标</b>
          <span>灰色 · 无可用指标</span>
        </div>
        <p>
          {{ measures[chosen][2] }}
          默认取筛选内最近一次通过记录。选用其他轮次仅更新当前点。
        </p>
      </section>
      <section class="inspector">
        <button
          class="outline source"
          @click="showSource"
          :disabled="selected?.id === data.scope.id"
        >
          {{
            selected?.id === data.scope.id ? "当前为来源记录" : "查看来源记录"
          }}
          · {{ data.scope.location_code }} · Item {{ data.scope.id.slice(-6) }}
        </button>
        <label
          >UE 点
          <select
            aria-label="UE 点"
            :value="location"
            @change="choose(($event.target as HTMLSelectElement).value)"
          >
            <option
              v-for="p in groups"
              :value="p.location_id"
              :key="p.location_id"
            >
              {{ p.code }} · {{ p.history.length }} 组
            </option>
          </select></label
        >
        <template v-if="active">
          <p>
            {{ active.xyz_m.join(" / ") }} m · 完成
            {{
              active.coverage == null
                ? "暂无记录"
                : Math.round(active.coverage * 100) + "%"
            }}
          </p>
          <template v-if="selected">
            <strong
              >{{ record ? "已选轮次" : "最近通过" }} ·
              {{ stamp(selected.triggered_at) }}</strong
            >
            <p>
              RSSI {{ numberText(selected.rssi) }} dBm · 估计 SNR
              {{ numberText(selected.snr) }} dB<br />相关性 P05
              {{ numberText(selected.corr, 4) }} · 参考包
              {{ selected.reference ?? "未记录" }}
            </p>
            <small
              >质检 {{ selected.algorithm || "未记录" }} · 第
              {{ selected.first_packet }} 包起共
              {{ selected.packet_count ?? "未记录" }} 包 · 审核 V{{
                selected.review_revision ?? "—"
              }}</small
            >
            <details
              v-if="selected.publications.length"
              class="published"
              :key="selected.id"
            >
              <summary>
                该路 H5 · {{ selected.publications.length }} 版 ·
                {{ publishedTemplate[selected.template] }}
              </summary>
              <small>补偿仅作用于派生数据，原始 CSI 不变。</small>
              <small v-for="p in selected.publications" :key="p.release_id">{{
                publicationText(p, selected.review_id)
              }}</small>
            </details>
            <p v-else>该路未发布</p>
            <div class="row">
              <button
                class="primary"
                :disabled="selected.status === 'collecting'"
                @click="emit('play', row(selected))"
              >
                回放本组</button
              ><button class="outline" @click="emit('locate', row(selected))">
                定位层级
              </button>
            </div>
          </template>
          <p v-else>没有通过记录，可选择下方其他轮次。</p>
          <h3>历次采集 · {{ active.history.length }}</h3>
          <button
            class="attempt"
            v-for="h in active.history"
            :key="h.id"
            :aria-pressed="selected?.id === h.id"
            @click="record = h.id"
          >
            {{ h.id === data.scope.id ? "来源 · " : ""
            }}{{ stamp(h.triggered_at) }} · {{ statuses[h.status] }} ·
            {{ h.package_id.slice(-6) }}
          </button>
        </template>
      </section>
    </div>
  </div>
</template>
<style scoped>
.space {
  display: grid;
  gap: 12px;
}
.split {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(270px, 26%);
  gap: 14px;
}
.inspector {
  padding: 16px;
  overflow: auto;
  max-height: 70vh;
  background: var(--soft);
  border-radius: 10px;
}
.source {
  margin-bottom: 12px;
  white-space: normal;
}
.published {
  margin-top: 10px;
  cursor: pointer;
}
.published small {
  display: block;
  white-space: pre-line;
  overflow-wrap: anywhere;
  margin-top: 8px;
}
section {
  min-width: 0;
}
p,
small {
  color: var(--muted);
  font-size: 13px;
}
.row {
  flex-wrap: wrap;
  margin: 8px 0;
}
select {
  max-width: 100%;
  width: auto;
}
i {
  width: 120px;
  height: 9px;
  border-radius: 5px;
}
.attempt {
  display: block;
  text-align: left;
  width: 100%;
  font-size: 13px;
}
.attempt[aria-pressed="true"] {
  background: var(--shade);
  color: var(--accent);
}
@media (max-width: 850px) {
  .split {
    grid-template-columns: 100%;
  }
  .inspector {
    max-height: none;
  }
}
</style>
