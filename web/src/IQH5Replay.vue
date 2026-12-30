<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef } from "vue";
import { RefreshCw } from "lucide-vue-next";
import { api, who } from "./api";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import IQAlignmentIssue, { type AlignmentIssue } from "./IQAlignmentIssue.vue";

type Item = { name: string; sha256: string };
type Segment = {
  index: number;
  receiver: number;
  model: "C5" | "S31" | null;
  role: string | null;
  round_id: string;
  segment_id: string;
  first_sample: number;
  sample_count: number;
  rate_hz: number;
  center_hz: number;
  duration_ms: number;
  valid_range: [number, number];
  gaps: [number, number][];
  order: "IQ" | "QI";
  order_verified: boolean;
  quality: IQResult["quality"];
  events: {
    id: string;
    role: "marker" | "target";
    slot_id: number;
    first: number;
    end: number;
  }[];
  location_code: string | null;
  planned_xyz_m: [number, number, number] | null;
};
type Report = {
  schema: "iq-h5/1";
  sha256: string;
  source: string;
  purpose: string;
  state: string;
  same_event_verified: boolean;
  relative_fit_supported: boolean;
  alignment?: AlignmentIssue;
  sample_sync_verified: false;
  absolute_time_verified: false;
  remote?: {
    total_blocks: number;
    repair_blocks: number;
    duration_ms: number;
  };
  stream?: {
    recorded_pairs: number;
    missing_pairs: number;
    longest_pairs: number;
    gaps: number;
    start_known: boolean;
    end_known: boolean;
    complete: boolean;
    simulated: boolean;
    stop_confirmed: boolean;
  };
  segments: Segment[];
  reviews: {
    decision: string | null;
    note: string;
    created_at: number | null;
  }[];
};
type Preview = IQResult & { order_verified: boolean };
type StationCheck = {
  status: "matched" | "unlinked" | "changed" | "mismatch";
  matched: boolean;
  reason: string;
  research_only: true;
  updates_progress: false;
  station: null | {
    project_name: string;
    job_name: string;
    task_name: string;
    plan_revision: number;
    ordinal: number;
    bs: string;
    receivers: { role: string; code: string }[];
    required: "same_event" | "aligned";
  };
};
const matchLabels = {
  matched: "计划一致",
  unlinked: "未附站次",
  changed: "计划已变更或不可用",
  mismatch: "计划不一致",
};

const labels: Record<string, string> = {
  "iq-anchor-dual-bench": "双接收台架",
  "s31-iqb1-bench": "S31 分块台架",
  offline: "离线文件",
  historical: "历史采集",
  listen: "监听采集",
  scheduled: "计划采集",
  research: "研究用",
  reviewed_snapshot: "审核快照",
  unreviewed: "未审核",
  pending_review: "待复核",
  accepted: "已通过",
  rejected: "已拒收",
};
const root = "iq/replay/files";
const files = shallowRef<Item[]>([]);
const file = ref("");
const info = shallowRef<Report>();
const check = shallowRef<StationCheck | null>();
const canCheck = computed(
  () =>
    !!who.value?.local &&
    ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname),
);
// Station lookup is optional, per file. Switching lanes must neither repeat nor
// invalidate it. A newly selected file (even the same digest) has a new report.
async function checkStation(report: Report) {
  if (!canCheck.value || report.source !== "iq-anchor-dual-bench") return;
  try {
    const value = await api<StationCheck>(
      root + "/" + report.sha256 + "/station",
    );
    if (info.value !== report) return;
    if (
      value.research_only !== true ||
      value.updates_progress !== false ||
      !Object.hasOwn(matchLabels, value.status) ||
      value.matched !== (value.status === "matched") ||
      (value.matched
        ? value.station?.receivers?.length !== 2
        : value.station !== null)
    ) {
      check.value = null;
      return;
    }
    check.value = value;
  } catch {
    if (info.value === report) check.value = null;
  }
}
const segment = shallowRef<Segment>();
const plot = shallowRef<Preview>();
const pending = ref(false),
  fault = ref("");
const rounds = computed(() => [
  ...new Set(info.value?.segments.map((s) => s.round_id)),
]);
const choices = computed(
  () =>
    info.value?.segments.filter(
      (s) => s.round_id === segment.value?.round_id,
    ) ?? [],
);
function segmentLabel(s: Segment) {
  const model = s.model ? " · " + s.model : "";
  const receiver = "接收 " + s.receiver;
  if (!/^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(s.segment_id))
    return receiver + model + " · 段 " + s.segment_id;
  // UUIDv7 IDs from one round often have the same timestamp prefix.
  const place = [s.role, s.location_code].filter(Boolean).join(" ");
  return (place || receiver) + model + " · …" + s.segment_id.slice(-8);
}
const stream = computed(() => info.value?.stream);
const singleRound = computed(
  () => !!(stream.value || info.value?.remote) && rounds.value.length === 1,
);
const milliseconds = (index: number, rate: number) =>
  +((index * 1000) / rate).toFixed(5);
const rangeText = (first: number, end: number, rate: number) =>
  milliseconds(first, rate) + "–" + milliseconds(end, rate) + " ms";
const interval = (s: Segment) =>
  rangeText(s.first_sample, s.first_sample + s.sample_count, s.rate_hz);
const timeline = computed(() => {
  const selected = segment.value;
  if (!stream.value || !selected) return;
  // Plot only declared sample intervals. No inferred extent beyond either end.
  const spans = choices.value
    .filter((s) => s.receiver === selected.receiver)
    .map((part) => ({
      first: part.first_sample,
      end: part.first_sample + part.sample_count,
      part,
    }));
  const gaps = selected.gaps.map(([first, end]) => ({
    first,
    end,
    part: null,
  }));
  const blocks = [...spans, ...gaps].sort((a, b) => a.first - b.first);
  const start = blocks[0].first,
    end = blocks[blocks.length - 1].end;
  return {
    start: milliseconds(start, selected.rate_hz),
    end: milliseconds(end, selected.rate_hz),
    blocks: blocks.map((b) => ({
      part: b.part,
      first: b.first,
      label:
        (b.part ? "实收段 " + b.part.segment_id : "缺口") +
        " · " +
        rangeText(b.first, b.end, selected.rate_hz),
      style: {
        left: (100 * (b.first - start)) / (end - start) + "%",
        width: (100 * (b.end - b.first)) / (end - start) + "%",
      },
    })),
  };
});
function stepTimeline(event: KeyboardEvent) {
  if (!["ArrowLeft", "ArrowRight", "Home", "End"].includes(event.key)) return;
  const buttons = Array.from(
    (event.currentTarget as HTMLElement).querySelectorAll("button"),
  );
  const current = buttons.indexOf(event.target as HTMLButtonElement);
  const next =
    event.key === "Home"
      ? 0
      : event.key === "End"
        ? buttons.length - 1
        : current + (event.key === "ArrowRight" ? 1 : -1);
  event.preventDefault();
  buttons[next]?.focus();
  buttons[next]?.click();
}
const peer = computed(() => {
  if (!info.value?.same_event_verified) return;
  const others = choices.value.filter(
    (s) => s.receiver !== segment.value?.receiver,
  );
  return others.length === 1 ? others[0] : undefined;
});
const events = computed(() => {
  const current = segment.value;
  if (!current) return [];
  const other = peer.value;
  return current.events.map((e) => {
    const twin = other?.events.find(
      (t) => t.id === e.id && t.role === e.role && t.slot_id === e.slot_id,
    );
    const start = (e.first * 1e6) / current.rate_hz;
    const delta =
      other && twin ? start - (twin.first * 1e6) / other.rate_hz : null;
    return {
      ...e,
      start: start.toFixed(2),
      duration: (((e.end - e.first) * 1e6) / current.rate_hz).toFixed(2),
      difference:
        delta === null ? "—" : (delta > 0 ? "+" : "") + delta.toFixed(2),
    };
  });
});
function pick(event: Event) {
  return (event.target as HTMLSelectElement).value;
}
function changeRound(id: string) {
  const next = info.value?.segments.filter((s) => s.round_id === id);
  if (next?.length)
    load(
      file.value,
      next.find((s) => s.receiver === segment.value?.receiver) ?? next[0],
    );
}

// The selected file and the selected segment share one generation. A late
// response (including a failed one) cannot replace a newer selection.
let generation = 0;
onMounted(() => load(""));
onUnmounted(() => {
  generation++;
  info.value = undefined;
});
async function load(key: string, part?: Segment) {
  const revision = ++generation;
  file.value = key;
  pending.value = true;
  fault.value = "";
  plot.value = undefined;
  segment.value = part;
  if (!part) {
    info.value = undefined;
    check.value = undefined;
  }
  try {
    if (!key) {
      const { items } = await api<{ items: Item[] }>(root);
      if (revision !== generation) return;
      if (
        !Array.isArray(items) ||
        !items.every((item) => /^[0-9a-f]{64}$/.test(item.sha256))
      )
        throw Error("回放文件列表无效。");
      files.value = items;
      return;
    }
    if (!files.value.some((item) => item.sha256 === key))
      throw Error("请选择已登记的 IQ H5 文件。");
    const path = root + "/" + key;
    if (!part) {
      const report = await api<Report>(path);
      if (revision !== generation) return;
      if (
        report.schema !== "iq-h5/1" ||
        report.sha256 !== key ||
        (report.source === "s31-esr2-spool") !== !!report.stream ||
        !report.segments?.length ||
        !report.segments.every(
          (s) => Number.isSafeInteger(s.index) && s.index >= 0,
        )
      )
        throw Error("文件指纹或数据段不匹配，请重新核对。");
      info.value = report;
      void checkStation(report);
      part = segment.value = report.segments[0];
    }
    const result = await api<Preview>(path + "/segments/" + part.index);
    if (revision !== generation) return;
    if (
      !result.verified ||
      result.order !== part.order ||
      result.order_verified !== part.order_verified ||
      result.rate_hz !== part.rate_hz ||
      result.center_hz !== part.center_hz ||
      result.sample_count !== part.sample_count ||
      !result.waveform?.i_min.length ||
      !result.spectrum?.freq_hz.length ||
      !result.stft?.dbfs.length
    )
      throw Error("波形与所选数据段不匹配，已停止显示。");
    plot.value = result;
  } catch (e) {
    if (revision === generation) fault.value = (e as Error).message;
  } finally {
    if (revision === generation) pending.value = false;
  }
}
</script>

<template>
  <section
    v-if="files.length || fault"
    class="stack replay"
    aria-label="IQ H5 回放"
  >
    <div class="paper stack">
      <div class="flow">
        <h2>IQ H5 回放</h2>
        <small>只读查看 Hub 已登记的文件，不连接设备</small>
      </div>
      <div
        class="selectors"
        :class="{ spool: singleRound }"
        v-if="files.length"
      >
        <label
          >回放文件
          <select :value="file" @change="load(pick($event))">
            <option disabled value="">请选择 IQ H5 文件</option>
            <option
              v-for="item in files"
              :key="item.sha256"
              :value="item.sha256"
            >
              {{ item.name }} · {{ item.sha256.slice(0, 8) }}
            </option>
          </select>
        </label>
        <template v-if="info && segment">
          <label v-if="!singleRound"
            >轮次
            <select
              :value="segment.round_id"
              @change="changeRound(pick($event))"
            >
              <option v-for="id in rounds" :key="id" :value="id">
                第 {{ id }} 轮
              </option>
            </select>
          </label>
          <label
            >接收路与数据段
            <select
              :value="segment.index"
              @change="
                load(
                  file,
                  choices.find((s) => s.index === Number(pick($event))),
                )
              "
            >
              <option v-for="s in choices" :key="s.index" :value="s.index">
                <template v-if="stream"
                  >段 {{ s.segment_id }} · {{ interval(s) }}</template
                >
                <template v-else>{{ segmentLabel(s) }}</template>
              </option>
            </select>
          </label>
        </template>
      </div>
      <section
        v-if="canCheck && info?.source === 'iq-anchor-dual-bench'"
        class="binding lined"
        aria-label="站次核对"
      >
        <template v-if="check">
          <strong>站次核对 · {{ matchLabels[check.status] }}</strong>
          <template v-if="check.station">
            <span
              >{{ check.station.project_name }} / {{ check.station.job_name }} /
              {{ check.station.task_name }} · V{{
                check.station.plan_revision
              }}
              · 第 {{ check.station.ordinal }} 站</span
            >
            <span
              >BS {{ check.station.bs }}
              <span v-for="r in check.station.receivers" :key="r.role">
                · {{ r.role }} {{ r.code }}</span
              >
              · 计划要求{{
                check.station.required === "aligned" ? "样本对齐" : "同一事件"
              }}
            </span>
          </template>
          <small>{{ check.reason }} 仅供研究，不登记审核或更新采集进度。</small>
        </template>
        <small v-else>{{
          check === null
            ? "暂时无法核对站次，可继续查看波形。"
            : "正在核对已发布站次…"
        }}</small>
      </section>
      <section
        v-if="stream && segment && timeline"
        class="stream lined"
        aria-label="S31 ESR2 长流实验"
      >
        <div class="flow">
          <strong>S31 ESR2 长流实验 · 仅限研究</strong>
          <strong v-if="stream.simulated" class="issue">合成数据</strong>
          <span :class="stream.complete ? 'stamp' : 'issue'">{{
            stream.complete
              ? "数据完整"
              : stream.gaps
                ? "数据有缺口"
                : "完整性未确认"
          }}</span>
          <span :class="{ issue: !stream.stop_confirmed }">{{
            stream.stop_confirmed ? "停机已确认" : "未确认停机"
          }}</span>
        </div>
        <small>
          实收 {{ stream.recorded_pairs.toLocaleString("en-US") }} 点 · 最长连续
          {{ milliseconds(stream.longest_pairs, segment.rate_hz) }} ms ·
          {{ stream.gaps }} 处缺口 · 已知缺失
          {{ stream.missing_pairs.toLocaleString("en-US") }} 点
        </small>
        <div
          class="track"
          role="group"
          aria-label="长流时间轴"
          @keydown="stepTimeline"
        >
          <template v-for="block in timeline.blocks" :key="block.first">
            <button
              v-if="block.part"
              :style="block.style"
              :aria-label="block.label"
              :title="block.label"
              :tabindex="segment.index === block.part.index ? 0 : -1"
              :aria-pressed="segment.index === block.part.index"
              @click="
                segment.index !== block.part.index && load(file, block.part)
              "
            />
            <span
              v-else
              role="img"
              class="gap"
              :style="block.style"
              :aria-label="block.label"
              :title="block.label"
            />
          </template>
        </div>
        <small class="key">
          <span>{{ timeline.start }} ms</span>
          <span><i class="active" />当前段</span>
          <span><i />实收</span>
          <span><i class="gap" />缺口</span>
          <span>{{ timeline.end }} ms</span>
        </small>
        <small v-if="!stream.start_known || !stream.end_known" class="issue">
          {{
            [!stream.start_known && "起点未知", !stream.end_known && "末尾未知"]
              .filter(Boolean)
              .join("、")
          }}，未记录的范围无法推算。
        </small>
        <small aria-live="polite">
          当前段 {{ interval(segment) }} ·
          选择实收区间或用方向键切段，波形从段首计时，不跨缺口。
        </small>
      </section>
      <p v-if="pending" role="status">
        {{ segment ? "正在读取波形…" : "正在核验文件…" }}
      </p>
      <div v-if="fault" role="alert" class="flow">
        {{ fault }}
        <button class="outline" @click="load(file, segment)">
          <RefreshCw />重试
        </button>
      </div>
      <template v-if="info && segment && plot">
        <div class="flow lined">
          <strong v-if="!stream"
            >{{ labels[info.source] ?? info.source }} ·
            {{ labels[info.purpose] ?? info.purpose }} ·
            {{ labels[info.state] ?? info.state }}</strong
          >
          <span class="stamp"
            >{{ stream ? "当前段已核对" : "完整性已核对" }} · CRC32
            {{ plot.crc32 }}</span
          >
          <span :class="{ issue: !segment.order_verified }"
            >{{ segment.order }} ·
            {{ segment.order_verified ? "顺序已标定" : "顺序未标定" }}</span
          >
        </div>
        <div class="flow">
          <span
            >{{ segment.center_hz / 1e6 }} MHz ·
            {{ segment.rate_hz / 1e6 }} MSa/s</span
          >
          <span
            >{{ segment.sample_count.toLocaleString("en-US") }} 点 ·
            {{ segment.duration_ms.toFixed(4) }} ms</span
          >
          <span
            v-if="
              segment.role || segment.location_code || segment.planned_xyz_m
            "
          >
            计划位置 {{ segment.role }} {{ segment.location_code }}
            <template v-if="segment.planned_xyz_m">
              · XYZ {{ segment.planned_xyz_m.join(" / ") }} m</template
            >
          </span>
        </div>
        <div class="flow">
          <span
            >有效值
            <strong
              >{{ segment.quality.rms_dbfs.toFixed(2) }} dBFS</strong
            ></span
          >
          <span
            >削顶
            <strong
              >{{ (segment.quality.clip_ratio * 100).toFixed(3) }}%</strong
            ></span
          >
          <span
            >能量差
            <strong
              >{{ segment.quality.imbalance_db.toFixed(2) }} dB</strong
            ></span
          >
        </div>
        <p
          v-if="info.source === 'scheduled' && !info.same_event_verified"
          class="issue"
        >
          双收研究包 · 同帧和样本对齐未验证。每路按各自采样起点回放。
        </p>
        <p
          v-else-if="info.source === 'scheduled' && info.same_event_verified"
          class="notice"
        >
          双收记录 ·
          已独立核对同一目标帧。两路保留各自的采样起点，相对拟合不能证明 ADC
          同步采样。
        </p>
        <IQAlignmentIssue
          v-if="
            info.source === 'scheduled' &&
            info.same_event_verified === true &&
            info.relative_fit_supported === false &&
            info.alignment?.error
          "
          :issue="info.alignment"
        />
        <div v-if="info.remote" class="flow" aria-label="无线回读记录">
          <strong
            >无线回读
            {{ (info.remote.duration_ms / 1000).toFixed(2) }} 秒</strong
          >
          <span
            >共 {{ info.remote.total_blocks }} 块 · 补读
            {{ info.remote.repair_blocks }} 块</span
          >
          <small>窗外有管理通信 · 采样静默未验证</small>
        </div>
        <p v-if="segment.quality.warnings.length" class="issue">
          {{ segment.quality.warnings.join(" · ") }}
        </p>
        <details v-if="segment.gaps.length" class="issue">
          <summary>
            本轮有 {{ segment.gaps.length }} 处缺口，仅绘制当前段
          </summary>
          <p v-for="(gap, i) in segment.gaps" :key="i">
            <template v-if="stream"
              >{{ rangeText(gap[0], gap[1], segment.rate_hz) }} ·
            </template>
            缺失样本 [{{ gap[0] }}, {{ gap[1] }})
          </p>
        </details>
        <section v-if="events.length" class="stack lined">
          <div class="flow">
            <strong>窗内事件 · µs</strong>
            <small
              >归档结论 ·
              {{
                info.same_event_verified ? "已核对同一事件" : "同一事件未确认"
              }}
              ·
              {{
                info.relative_fit_supported ? "支持相对拟合" : "相对拟合未通过"
              }}</small
            >
          </div>
          <table>
            <thead>
              <tr>
                <th>事件</th>
                <th>起点</th>
                <th>持续</th>
                <th v-if="peer">起点差</th>
              </tr>
            </thead>
            <tbody>
              <tr
                v-for="e in events"
                :key="e.id"
                :class="{ target: e.role === 'target' }"
              >
                <td>
                  {{ e.id }} · {{ e.role === "target" ? "目标" : "标记" }}
                </td>
                <td>{{ e.start }}</td>
                <td>{{ e.duration }}</td>
                <td v-if="peer">{{ e.difference }}</td>
              </tr>
            </tbody>
          </table>
          <small
            >时间以各路采集窗口起点为零。<template v-if="peer"
              >起点差为接收 {{ segment.receiver }} 减接收
              {{ peer.receiver }}。</template
            >这些数值不能证明硬件同步或绝对时间一致。</small
          >
        </section>
        <details v-if="info.reviews.length">
          <summary>审核记录（{{ info.reviews.length }}）</summary>
          <div v-for="(review, i) in info.reviews" :key="i" class="review">
            <strong>{{
              review.decision
                ? (labels[review.decision] ?? review.decision)
                : "无结论"
            }}</strong>
            <small v-if="review.created_at !== null">
              ·
              {{
                new Date(review.created_at).toLocaleString("zh-CN", {
                  hour12: false,
                })
              }}</small
            >
            <p>{{ review.note }}</p>
          </div>
        </details>
        <details>
          <summary>样本范围与文件指纹</summary>
          <p>
            完整段编号 <code>{{ segment.segment_id }}</code>
          </p>
          <p>
            段首在本轮的样本序号 {{ segment.first_sample }} · 段内有效范围 [{{
              segment.valid_range[0]
            }}, {{ segment.valid_range[1] }})
          </p>
          <p>
            文件 SHA-256 <code>{{ info.sha256 }}</code>
          </p>
          <p>
            数据段 SHA-256 <code>{{ plot.sha256 }}</code>
          </p>
        </details>
      </template>
    </div>
    <IQPlots v-if="plot" :data="plot" />
  </section>
</template>

<style scoped>
.replay,
.stack {
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.selectors {
  display: grid;
  grid-template-columns: minmax(0, 2fr) minmax(100px, 0.6fr) minmax(0, 1fr);
  gap: 14px;
}
.selectors.spool {
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
select {
  height: 43px;
  text-overflow: ellipsis;
}
.stream {
  display: grid;
  gap: 7px;
  font-variant-numeric: tabular-nums;
}
.stream .flow {
  gap: 5px 14px;
}
.track {
  position: relative;
  height: 38px;
  margin-top: 3px;
}
.track > * {
  position: absolute;
  inset-block: 0;
  border: 0;
  border-radius: 0;
  min-width: 0;
  min-height: 0;
  padding: 0;
  box-shadow: inset 0 0 0 1px var(--panel);
}
.track button,
.key i {
  background: var(--soft);
  box-shadow: inset 0 0 0 1px var(--selection-edge);
}
.track button[aria-pressed="true"],
.key .active {
  background: var(--accent);
}
.track button:hover,
.track button:focus-visible {
  z-index: 1;
  outline: 2px solid var(--ink);
  outline-offset: 1px;
}
.track .gap,
.key .gap {
  background: repeating-linear-gradient(
    135deg,
    var(--warn-bg) 0 4px,
    var(--warm) 4px 6px
  );
}
.key {
  display: flex;
  flex-wrap: wrap;
  justify-content: space-between;
  gap: 3px 6px;
}
.key i {
  display: inline-block;
  width: 10px;
  height: 10px;
  margin-right: 3px;
}
.binding {
  display: grid;
  gap: 6px;
  overflow-wrap: anywhere;
}
[role="alert"] {
  color: var(--bad);
}
table {
  width: 100%;
  border-collapse: collapse;
  font-variant-numeric: tabular-nums;
}
th,
td {
  padding: 6px 10px;
  text-align: right;
}
th {
  font-weight: 500;
  color: var(--secondary);
}
th:first-child,
td:first-child {
  text-align: left;
}
.target {
  background: var(--shade);
  color: var(--accent);
  font-weight: 600;
}
summary {
  cursor: pointer;
  color: var(--accent);
  font-weight: 550;
}
details p,
.review {
  margin-top: 6px;
  white-space: pre-wrap;
  overflow-wrap: anywhere;
}
@media (max-width: 720px) {
  .paper {
    padding: 14px;
  }
  .selectors {
    grid-template-columns: minmax(0, 1fr) minmax(0, 2fr);
    gap: 10px;
  }
  .selectors.spool {
    grid-template-columns: minmax(0, 1fr);
  }
  label:first-child {
    grid-column: 1/-1;
  }
  table {
    font-size: 12px;
  }
  th,
  td {
    padding: 5px 2px;
  }
}
</style>
