<script setup lang="ts">
import ThemePicker from "./ThemePicker.vue";
import { ref, computed, onMounted, onUnmounted, shallowRef } from "vue";
import { ArrowLeft, FolderOpen, Play, Pause } from "lucide-vue-next";
import { api } from "./api";
import Waterfall from "./Waterfall.vue";
import PacketSummary from "./PacketSummary.vue";
import { publishedCounts } from "./captureCounts";
import ResponsePlot from "./ResponsePlot.vue";
const props = defineProps<{ release?: string }>();
const emit = defineEmits<{ close: [] }>();
const meta = shallowRef(),
  gid = ref(""),
  data = shallowRef(),
  problem = ref(""),
  waiting = ref(false),
  signal = ref(""),
  indices = ref<Record<string, number>>({}),
  changed = ref(0);
const options = [
  ["align", "公共相位"],
  ["slope", "去斜率"],
  ["template", "模板补偿"],
  ["normalize", "归一幅度"],
] as const;
const opts = ref({
  align: false,
  slope: false,
  template: false,
  normalize: false,
});
const names: Record<string, string> = {
  snapshot: "快照",
  tx: "发射点",
  bs: "基站 BS",
  rx: "接收点",
  rx_ant: "接收天线",
  tx_ant: "发射天线",
  link: "链路",
  sample: "终端 UE",
  role: "UE 角色",
  processed: "发布结果",
  raw: "原始包",
  estimated: "估计值",
  truth: "仿真真值",
};
const group = computed(() => meta.value?.groups[gid.value]);
const axes = computed<string[]>(
  () =>
    group.value?.axes.filter(
      (v: string) =>
        v !== "subcarrier" &&
        !(v === "snapshot" && ["truth", "raw"].includes(signal.value)),
    ) || [],
);
const size = (a: string) => group.value.shape[group.value.axes.indexOf(a)];
const target = computed(() =>
  axes.value.includes("sample")
    ? "sample"
    : axes.value.includes("link")
      ? "link"
      : "rx",
);
const sim = computed(() => meta.value?.source_kind === "simulation");
const uplink = computed(() => group.value?.direction === "UL");
function axisName(a: string) {
  return !sim.value && a === "tx" ? names.bs : names[a];
}
function direction(g: any) {
  return g?.direction === "UL" ? "上行 · UE → BS" : "下行 · BS → UE";
}
function coordinateName(a: string) {
  if (sim.value) return a;
  if (a === "target") return "计划 UE";
  return (
    (a === "tx" ? group.value.tx_role : group.value.rx_role) +
    " · " +
    a.toUpperCase()
  );
}
const first = ref(1),
  last = ref(1),
  frame = ref(0),
  playing = ref(false),
  count = ref(0),
  fileName = ref("");
const info = computed(() => data.value?.provenance);
const counts = computed(() =>
  publishedCounts(info.value?.item, info.value?.target_count),
);
const frequency = computed(() => data.value?.frequencies_hz);
const limit = computed(() =>
  Math.floor(65536 / group.value.frequencies_hz.length),
);
const series = computed(() => signal.value === "raw");
const valid = computed(() => data.value?.valid_mask[frame.value]);
const plot = computed(() => {
  if (!data.value) return;
  const d = data.value,
    n = d.frequencies_hz.length,
    offset = frame.value * n;
  const pick = (x: number[]) =>
    x
      .slice(offset, offset + n)
      .map((v, i) => (d.tone_mask[offset + i] ? v : 0));
  return {
    result: { i: pick(d.real), q: pick(d.imag) },
    raw: d.original ? { i: pick(d.original.i), q: pick(d.original.q) } : null,
  };
});
let ticker = 0;
function stop() {
  clearInterval(ticker);
  playing.value = false;
}
function play() {
  if (playing.value) return stop();
  playing.value = true;
  ticker = window.setInterval(
    () => (frame.value = (frame.value + 1) % data.value.valid_mask.length),
    140,
  );
}
async function dispose() {
  stop();
  const id = meta.value?.view_id;
  meta.value = undefined;
  data.value = undefined;
  if (id) await api("views/" + id, {}, "DELETE").catch(() => {});
}
onUnmounted(dispose);
async function open(payload: unknown) {
  await dispose();
  waiting.value = true;
  problem.value = "";
  try {
    meta.value = await api("views", payload);
    gid.value = Object.keys(meta.value.groups)[0];
    if (props.release) {
      const current = await api("releases/" + props.release);
      changed.value = new Set([
        ...current.changed_reviews,
        ...current.changed_annotations,
      ]).size;
    }
    await reset();
  } catch (e) {
    problem.value = (e as Error).message;
  } finally {
    waiting.value = false;
  }
}
onMounted(() => {
  if (props.release) open({ release_id: props.release });
});
function choose(e: Event) {
  const input = e.target as HTMLInputElement;
  const f = input.files?.[0];
  if (!f) return;
  fileName.value = f.name;
  const payload = new FormData();
  payload.append("file", f);
  input.value = "";
  open(payload);
}
async function reset() {
  signal.value = meta.value.signals[0];
  indices.value = {};
  for (const a of group.value.axes) indices.value[a] = 1;
  opts.value = {
    align: false,
    slope: false,
    template: false,
    normalize: false,
  };
  await read();
}
function desc(a: string) {
  const m = group.value,
    i = indices.value[a] - 1;
  return a === "sample"
    ? m[uplink.value ? "tx" : "rx"][i]?.code + " · 第 " + m.rounds[i] + " 轮"
    : a === "role"
      ? m.roles[i]
      : m[a === "bs" ? "rx" : a]?.[i]?.code || "";
}
function shift(a: string, i: number) {
  if (i < 1 || i > size(a) || waiting.value) return;
  indices.value[a] = i;
  read();
}
async function read(range = false, focus?: number) {
  stop();
  waiting.value = true;
  problem.value = "";
  data.value = null;
  frame.value = 0;
  try {
    const idx: Record<string, number> = {};
    for (const a of axes.value) {
      if (
        !Number.isInteger(indices.value[a]) ||
        indices.value[a] < 1 ||
        indices.value[a] > size(a)
      )
        throw Error(names[a] + "超出范围");
      idx[a] = indices.value[a] - 1;
    }
    const base = "views/" + meta.value.view_id + "/slice";
    const payload = { group_id: gid.value, signal: signal.value, indices: idx };
    if (series.value && !range) {
      const d = await api(base, payload);
      count.value = d.provenance.raw_count;
      first.value = 1 + Math.floor((focus ?? 0) / limit.value) * limit.value;
      last.value = Math.min(count.value, first.value + limit.value - 1);
    }
    const ranges = series.value ? { event: [first.value - 1, last.value] } : {};
    data.value = await api(base, {
      ...payload,
      ranges,
      processing: signal.value === "processed" ? {} : opts.value,
    });
    if (focus != null) frame.value = focus - first.value + 1;
  } catch (e) {
    problem.value = (e as Error).message;
  } finally {
    waiting.value = false;
  }
}
function switchSignal(s: string, focus?: number) {
  if (s === "raw" && signal.value === "processed" && focus == null)
    focus =
      info.value?.contributors[
        indices.value.snapshot ? indices.value.snapshot - 1 : 0
      ];
  signal.value = s;
  read(false, focus);
}
const points = computed(() => {
  const g = group.value;
  if (!g) return [];
  const pts = ["tx", "rx"].flatMap((a) =>
    g[a].map((p: any, i: number) => ({ ...p, a, i })),
  );
  const xy = pts.map((p) => p.xyz_m);
  const xs = xy.map((p) => p[0]),
    ys = xy.map((p) => p[1]);
  const left = Math.min(...ys),
    top = Math.max(...xs);
  const scale = Math.min(
    240 / Math.max(0.1, Math.max(...ys) - left),
    150 / Math.max(0.1, top - Math.min(...xs)),
  );
  return pts.map((p) => ({
    ...p,
    x: 20 + (p.xyz_m[1] - left) * scale,
    y: 20 + (top - p.xyz_m[0]) * scale,
    axis: uplink.value
      ? p.a === "tx"
        ? target.value
        : "bs"
      : p.a === "rx"
        ? target.value
        : "tx",
  }));
});
function active(p: any) {
  if (target.value === "link")
    return p.i === (p.axis === "link" ? info.value?.row : info.value?.column);
  return indices.value[p.axis] === p.i + 1;
}
</script>
<template>
  <header class="bar" v-if="!release">
    <strong>CSI Lab　/　H5 查看器</strong><span class="grow" />本机只读
    <ThemePicker />
  </header>
  <main class="viewer">
    <div class="row">
      <button class="outline" v-if="release" @click="emit('close')">
        <ArrowLeft />返回数据集
      </button>
      <template v-else>
        <label class="pick"
          ><FolderOpen :size="17" /> 打开本机 H5<input
            :disabled="waiting"
            type="file"
            accept=".h5,.hdf5"
            @change="choose"
        /></label>
        <span>{{ fileName || "支持实采发布文件和 Sionna 仿真文件" }}</span>
        <button
          v-if="meta"
          :disabled="waiting"
          @click="
            dispose();
            fileName = '';
          "
        >
          关闭文件
        </button>
      </template>
      <span class="grow" /><span v-if="waiting">读取中…</span>
      <template v-if="meta"
        ><b
          >{{ sim ? "仿真" : "实采 · " + direction(group) }}　{{
            meta.schema_version
          }}</b
        ><small
          >{{ (meta.size_bytes / 1048576).toFixed(2) }} MB</small
        ></template
      >
    </div>
    <p class="warn" role="alert" v-if="problem">{{ problem }}</p>
    <p class="warn" v-if="changed">
      发布后有 {{ changed }} 组审核或标注发生变更。这里保留发布时的记录。
    </p>
    <fieldset v-if="group" :disabled="waiting">
      <div class="grid">
        <section>
          <div class="row">
            <h2>位置与链路</h2>
            <span class="grow" /><small>单位 m</small>
          </div>
          <label
            >配置组<select v-model="gid" @change="reset">
              <option v-for="(g, key) in meta.groups" :value="key">
                {{
                  g.radio.phy
                    ? direction(g) +
                      " · " +
                      g.radio.phy +
                      " · CH " +
                      g.radio.channel
                    : "仿真"
                }}
                · {{ g.shape.join(" × ") }}
              </option>
            </select></label
          >
          <svg class="map" viewBox="0 0 280 190" v-if="points.length">
            <g v-for="p in points">
              <circle
                :cx="p.x"
                :cy="p.y"
                :r="active(p) ? 5 : 3"
                :fill="p.a === 'tx' ? 'var(--map-tx)' : 'var(--map-rx)'"
                :opacity="active(p) ? 1 : 0.4"
                @click="target !== 'link' && shift(p.axis, p.i + 1)"
              >
                <title>{{ p.code }} · {{ p.xyz_m.join(", ") }}</title>
              </circle>
            </g>
          </svg>
          <small>橙色 Tx · 蓝色 Rx · 纵向 +X，横向 +Y</small>
          <div class="fields">
            <label v-for="a in axes" :key="a"
              >{{ axisName(a) }} / {{ size(a)
              }}<input
                type="number"
                :aria-label="axisName(a)"
                min="1"
                :max="size(a)"
                v-model.number="indices[a]"
                @change="read()"
              /><small v-if="desc(a)">{{ desc(a) }}</small></label
            >
          </div>
          <div class="row">
            <button
              class="outline"
              :disabled="indices[target] <= 1"
              @click="shift(target, indices[target] - 1)"
            >
              上一点</button
            ><button
              class="outline"
              :disabled="indices[target] >= size(target)"
              @click="shift(target, indices[target] + 1)"
            >
              下一点
            </button>
          </div>
          <div class="coord" v-if="data">
            <p v-for="(c, a) in data.coordinates">
              {{ coordinateName(String(a)) }} · {{ c.code }}　{{
                c.xyz_m?.map((v: number) => v.toFixed(3)).join(" , ")
              }}
            </p>
          </div>
        </section>
        <section>
          <div class="row">
            <h2>信道频率响应</h2>
            <span class="grow" />
            <div class="switch">
              <button
                v-for="s in meta.signals"
                :class="{ on: s === signal }"
                @click="switchSignal(s)"
              >
                {{ names[s] }}
              </button>
            </div>
          </div>
          <div v-if="signal !== 'processed'" class="row">
            <label
              v-for="[key, label] in options"
              class="tick"
              v-show="key !== 'template' || meta.recipe?.processing.template"
              ><input
                type="checkbox"
                v-model="opts[key]"
                @change="read(series)"
              />{{ label }}</label
            >
          </div>
          <p v-else>
            发布处理 ·
            {{
              options
                .filter(([k]) => meta.recipe.processing[k])
                .map((v) => v[1])
                .join(" / ") || "未校正"
            }}
            · {{ meta.recipe.strategy }}　{{
              meta.completeness === "partial" ? "部分发布" : ""
            }}
          </p>
          <p v-if="meta.calibration" style="overflow-wrap: anywhere">
            文件内嵌 · {{ meta.calibration.name }} ·
            {{ meta.calibration.version }} · SHA-256
            {{ meta.calibration.sha256 }}
          </p>
          <div class="row" v-if="series">
            <label
              >起始包<input
                v-model.number="first"
                min="1"
                type="number" /></label
            ><label
              >结束包<input v-model.number="last" :max="count" type="number"
            /></label>
            <button class="outline" @click="read(true)">查看范围</button
            ><span>共 {{ count }} 包 · 每页至多 {{ limit }} 包</span>
            <small v-if="counts && count > counts.target"
              >原始包包含正式窗口外的有效记录。</small
            >
          </div>
          <template v-if="data">
            <div class="row">
              <b>{{ frequency.length }} 个子载波</b
              ><small
                >{{ (frequency[0] / 1e6).toFixed(4) }} –
                {{ (frequency.at(-1) / 1e6).toFixed(4) }} MHz</small
              ><span v-if="series"
                >第 {{ first + frame }} 包 · 序号 #{{ info.seq[frame] }} ·
                {{ info.rssi[frame] }} dBm</span
              >
            </div>
            <ResponsePlot
              v-if="valid && plot"
              :key="gid"
              :freq="frequency"
              :result="plot.result"
              :raw="plot.raw"
            />
            <p v-else class="warn">无有效记录 · 补位或无效包</p>
            <template v-if="series"
              ><div class="play">
                <button class="primary" @click="play">
                  <Pause v-if="playing" /><Play v-else />{{
                    playing ? "暂停" : "播放"
                  }}</button
                ><input
                  type="range"
                  aria-label="当前包"
                  min="0"
                  :max="data.valid_mask.length - 1"
                  v-model.number="frame"
                />
              </div>
              <Waterfall :data="data" :row="frame" @jump="frame = $event" />
            </template>
            <template v-if="!sim">
              <div class="source">
                <b>来源 · {{ info.role }} 路</b>
                <PacketSummary v-if="counts" :stats="counts" />
                <small v-if="counts && info.item.unmatched_count"
                  >另有
                  {{ info.item.unmatched_count }}
                  个有效包未配对，未计入冗余。</small
                >
                <p>Package　{{ info.package_id }}</p>
                <p>Item　{{ info.item.item_id }}</p>
                <p>
                  已通过 · {{ info.contributors.length }} 个贡献包 · 共
                  {{ info.raw_count }} 个原始包
                </p>
                <details>
                  <summary>原始包与审核快照</summary>
                  <button
                    v-for="i in info.contributors"
                    @click="switchSignal('raw', i)"
                  >
                    第 {{ i + 1 }} 包
                  </button>
                  <pre>{{
                    JSON.stringify(
                      {
                        review: info.review,
                        quality: info.quality,
                        arrival: info.arrival,
                        recipe: meta.recipe,
                        calibration: meta.calibration,
                      },
                      null,
                      2,
                    )
                  }}</pre>
                </details>
              </div>
            </template>
          </template>
        </section>
      </div>
    </fieldset>
  </main>
</template>
<style scoped>
.viewer {
  max-width: 1360px;
  padding: 24px 3%;
  overflow-wrap: anywhere;
}
fieldset {
  margin: 16px 0;
  padding: 0;
  min-width: 0;
  border: 0;
}
.grid {
  display: grid;
  gap: 18px;
  grid-template-columns: minmax(250px, 28%) minmax(0, 1fr);
  align-items: start;
}
section {
  background: var(--panel);
  padding: 20px;
  border-radius: 12px;
  border: 1px solid var(--line);
  display: grid;
  gap: 14px;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.fields {
  display: grid;
  grid-template-columns: 1fr 1fr;
  gap: 10px;
}
.play {
  display: flex;
  gap: 10px;
  align-items: center;
}
.tick,
.row,
.pick {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 10px;
}
.pick {
  background: var(--action);
  color: var(--on-action);
  border-radius: 7px;
  padding: 10px 14px;
  cursor: pointer;
}
.pick:hover {
  background: var(--action-hover);
}
.pick:focus-within {
  outline: 2px solid var(--accent);
  outline-offset: 2px;
}
.pick input {
  position: absolute;
  opacity: 0;
  width: 1px;
}
.row input[type="number"] {
  width: 96px;
}
.map {
  width: 100%;
  max-height: 190px;
  background: var(--soft);
  border-radius: 8px;
}
circle,
summary {
  cursor: pointer;
}
.source,
.coord {
  background: var(--soft);
  padding: 14px;
  border-radius: 8px;
  font-size: 13px;
  overflow-wrap: anywhere;
}
.source .packet-summary {
  margin-top: 8px;
}
b,
summary {
  color: var(--accent);
}
.warn {
  padding: 12px;
  border-radius: 8px;
  color: var(--warm);
  background: var(--warn-bg);
  margin: 10px 0;
}
.warn[role="alert"] {
  color: var(--bad);
  background: var(--bad-bg);
}
pre {
  white-space: pre-wrap;
  max-height: 300px;
  overflow: auto;
}
@media (max-width: 780px) {
  .grid {
    grid-template-columns: minmax(0, 1fr);
  }
  section {
    padding: 12px;
  }
}
</style>
