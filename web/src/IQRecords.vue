<script setup lang="ts">
import { computed, nextTick, onUnmounted, ref, shallowRef, watch } from "vue";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Download,
  RefreshCw,
  Search,
} from "lucide-vue-next";
import { api } from "./api";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import IQAnchorRun, {
  type AnchorLane,
  type AnchorRecovery,
  type AnchorTransmission,
} from "./IQAnchorRun.vue";
import { useAnchorDecode, type AnchorDecode } from "./iqAnchorDecode";
import IQSegmentIssues, {
  type CaptureRecovery,
  hasReadoutReceipt,
  s31Readout,
} from "./IQSegmentIssues.vue";
import IQWirelessEvidence, {
  wirelessPending,
  type WirelessRecovery,
} from "./IQWirelessEvidence.vue";

const labels = {
  queued: "等待设备",
  recording: "正在接收",
  stopping: "正在停止",
  pending_review: "待复核",
  accepted: "已通过",
  rejected: "已拒收",
  interrupted: "已中断",
  incomplete: "未完成",
};
type State = keyof typeof labels;
type Row = {
  run_id: string;
  package_id: string;
  state: State;
  created_at: number;
  project_name: string;
  job_name: string;
  task_name: string;
  plan_revision: number;
  ordinal: number;
  location_code: string;
  device_name: string;
  bridge_device_name?: string | null;
  tx_device_name?: string | null;
  readout?: string | null;
  center_hz: number;
  rounds: number;
  valid_rounds: number;
  profile: string;
  reviewer_name: string | null;
  order_verified: boolean;
};
type Option = { id: string; name: string };
type Listing = {
  total: number;
  items: Row[];
  filters: { projects: Option[]; jobs: Option[]; tasks: Option[] };
};
type Detail = {
  run_id: string;
  version: number;
  station_id?: string;
  plan_version_id?: string;
  decode?: AnchorDecode;
  state: State;
  recovery?: WirelessRecovery & CaptureRecovery & AnchorRecovery;
  transmission?: AnchorTransmission;
  error: string | null;
  plan_hash: string;
  snapshot: {
    lanes?: AnchorLane[];
    bridge_device_name?: string | null;
    station: { rx: { role: string; xyz_m: number[]; reference: string }[] };
    previous_run_id?: string;
    preflight: {
      readout?: string;
      sample_rate_hz: number;
      order: string;
      order_verified: boolean;
    };
  };
  reviews: {
    decision: State;
    note: string;
    created_at: number;
    operator_id: string;
  }[];
  segments: {
    lane?: number;
    round_no: number;
    error: string | null;
    metadata: {
      sample_count: number;
      expected_pairs: number;
      sha256: string;
      byte_count?: number;
    };
    quality: { warnings: string[] };
  }[];
};
const props = defineProps<{ scope?: Record<string, string> }>();
const limit = 25;
const panel = ref<HTMLElement>();
const project = ref(""),
  job = ref(""),
  task = ref(""),
  status = ref(""),
  query = ref("");
const result = shallowRef<Listing>(),
  offset = ref(0),
  busy = ref(false),
  error = ref("");
const row = shallowRef<Row>(),
  record = shallowRef<Detail>(),
  chart = shallowRef<IQResult>();
const round = ref(1);
const readout = computed(
  () => record.value?.snapshot.preflight.readout ?? row.value?.readout,
);
const verification = useAnchorDecode(record, busy);
const active = computed(
  () => readout.value === "anchor" || row.value?.readout === "anchor",
);
const pending = computed(
  () => record.value && wirelessPending(readout.value, record.value.state),
);
const valid = computed(() =>
  pending.value || active.value
    ? []
    : record.value?.segments.filter(
        (s) =>
          !s.error &&
          hasReadoutReceipt(s, readout.value, record.value?.recovery),
      ) || [],
);
const selected = computed(() =>
  valid.value.find((s) => s.round_no === round.value),
);
const time = (stamp: number) =>
  new Date(stamp).toLocaleString("zh-CN", { hour12: false });
let serial = 0,
  scrollTop = 0;

async function request(fn: (n: number) => Promise<void>) {
  const n = ++serial;
  busy.value = true;
  error.value = "";
  try {
    await fn(n);
  } catch (e) {
    if (n === serial) error.value = (e as Error).message;
  } finally {
    if (n === serial) busy.value = false;
  }
}
async function load(skip = 0) {
  await request(async (n) => {
    const params = new URLSearchParams({
      project_id: project.value,
      job_id: job.value,
      task_id: task.value,
      status: status.value,
      q: query.value.trim(),
      limit: String(limit),
      offset: String(skip),
    });
    const data = await api<Listing>("iq/records?" + params);
    if (n !== serial) return;
    if (skip && !data.items.length) {
      await load(0);
      return;
    }
    result.value = data;
    offset.value = skip;
    if (panel.value) panel.value.scrollTop = 0;
  });
}
function change(level: string) {
  if (level === "project") job.value = "";
  if (level === "project" || level === "job") task.value = "";
  void load();
}
function reset(scope?: Record<string, string>) {
  row.value = undefined;
  record.value = undefined;
  chart.value = undefined;
  project.value = scope?.project_id || "";
  job.value = scope?.job_id || "";
  task.value = scope?.task_id || "";
  status.value = query.value = "";
  void load();
}
async function waveform() {
  chart.value = undefined;
  if (!record.value || !selected.value) return;
  const path =
    "iq/runs/" + record.value.run_id + "/preview?round_no=" + round.value;
  await request(async (n) => {
    const value = await api<IQResult>(path);
    if (n === serial) chart.value = value;
  });
}
async function inspect(item: Row) {
  scrollTop = panel.value?.scrollTop || 0;
  row.value = item;
  record.value = undefined;
  chart.value = undefined;
  if (panel.value) panel.value.scrollTop = 0;
  await nextTick();
  panel.value?.querySelector<HTMLButtonElement>(".back")?.focus();
  await request(async (n) => {
    const detail = await api<Detail>("iq/runs/" + item.run_id);
    if (n !== serial) return;
    if (detail.run_id !== item.run_id)
      throw Error("录制与所选记录不符，请刷新列表。");
    record.value = detail;
    if (valid.value.length) {
      round.value = valid.value[0].round_no;
      await waveform();
    }
  });
}
async function back() {
  const id = row.value?.run_id;
  ++serial;
  busy.value = false;
  error.value = "";
  row.value = undefined;
  record.value = undefined;
  chart.value = undefined;
  await nextTick();
  if (panel.value) panel.value.scrollTop = scrollTop;
  panel.value
    ?.querySelector<HTMLButtonElement>('[data-run="' + id + '"]')
    ?.focus({ preventScroll: true });
}
watch(
  () => props.scope,
  (scope) => reset(scope),
  { immediate: true },
);
onUnmounted(() => ++serial);
</script>

<template>
  <section ref="panel" class="iq-catalog" aria-label="IQ 记录">
    <template v-if="!row">
      <div class="flow">
        <h2>IQ 记录</h2>
        <span role="status" class="muted">{{
          busy ? "查询中…" : (result?.total ?? 0) + " 组"
        }}</span>
        <span class="grow" />
        <button :disabled="busy" @click="reset()">清空筛选</button>
        <button class="outline" :disabled="busy" @click="load(offset)">
          <RefreshCw />刷新
        </button>
      </div>
      <form class="filters" @submit.prevent="load()">
        <label
          >项目
          <select v-model="project" @change="change('project')">
            <option value="">全部项目</option>
            <option
              v-if="
                project &&
                !result?.filters.projects.some((p) => p.id === project)
              "
              :value="project"
            >
              当前项目
            </option>
            <option
              v-for="p in result?.filters.projects"
              :key="p.id"
              :value="p.id"
            >
              {{ p.name }}
            </option>
          </select>
        </label>
        <label
          >Job
          <select v-model="job" @change="change('job')">
            <option value="">全部 Job</option>
            <option
              v-if="job && !result?.filters.jobs.some((p) => p.id === job)"
              :value="job"
            >
              当前 Job
            </option>
            <option v-for="j in result?.filters.jobs" :key="j.id" :value="j.id">
              {{ j.name }}
            </option>
          </select>
        </label>
        <label
          >任务
          <select v-model="task" @change="load()">
            <option value="">全部任务</option>
            <option
              v-if="task && !result?.filters.tasks.some((p) => p.id === task)"
              :value="task"
            >
              当前任务
            </option>
            <option
              v-for="t in result?.filters.tasks"
              :key="t.id"
              :value="t.id"
            >
              {{ t.name }} · {{ t.id.slice(-6) }}
            </option>
          </select>
        </label>
        <label
          >记录状态
          <select v-model="status" @change="load()">
            <option value="">全部状态</option>
            <option v-for="(text, key) in labels" :key="key" :value="key">
              {{ text }}
            </option>
          </select>
        </label>
        <div class="search">
          <input
            v-model="query"
            type="search"
            maxlength="160"
            aria-label="检索 IQ 记录"
            title="可按点位、接收板或桥接板名称、批注和编号搜索"
            placeholder="点位、设备、批注或编号"
          />
          <button type="submit" class="primary" :disabled="busy">
            <Search />搜索
          </button>
        </div>
      </form>
      <p v-if="error" role="alert">{{ error }}</p>
      <p v-else-if="!busy && !result?.items.length" class="empty">
        当前范围没有 IQ 记录。可清空筛选查看其他项目。
      </p>
      <div v-if="result && !error" class="results" :aria-busy="busy">
        <button
          v-for="item in result.items"
          :key="item.run_id"
          :data-run="item.run_id"
          class="entry"
          :disabled="busy"
          @click="inspect(item)"
        >
          <span
            ><strong
              >第 {{ item.ordinal }} 站 · {{ item.location_code }}</strong
            >
            <small>{{ time(item.created_at) }}</small></span
          >
          <span
            ><strong>{{ item.task_name }}</strong>
            <small>{{ item.project_name }} / {{ item.job_name }}</small></span
          >
          <span
            >{{ item.device_name }} · {{ item.center_hz / 1e6 }} MHz
            <small v-if="item.readout === 'iqw1'"
              >无线监听试验 · 桥接
              {{ item.bridge_device_name || "未记录" }}</small
            >
            <small v-if="item.readout === 'anchor'"
              >主动双收试验 · {{ item.tx_device_name || "参考板" }} 发射</small
            >
            <small v-if="s31Readout(item.readout, item.profile)">{{
              s31Readout(item.readout, item.profile)
            }}</small>
            <small>
              <template v-if="item.readout === 'anchor'"
                >同帧核验见详情 · 样本对齐未验证</template
              >
              <template v-else-if="wirelessPending(item.readout, item.state)">{{
                wirelessPending(item.readout, item.state)
              }}</template>
              <template
                v-else-if="
                  item.readout === 'iqb1' &&
                  !['accepted', 'pending_review', 'rejected'].includes(
                    item.state,
                  )
                "
                >回读与释放状态见详情</template
              >
              <template v-else
                >{{ item.valid_rounds }} / {{ item.rounds }} 轮完整</template
              >
              <span v-if="!item.order_verified"> · 分量顺序未标定</span>
            </small></span
          >
          <span class="state" :class="item.state">{{
            labels[item.state]
          }}</span>
          <ChevronRight />
        </button>
        <div class="flow pages" v-if="result.total > limit">
          <button
            :disabled="busy || !offset"
            class="outline"
            @click="load(offset - limit)"
          >
            <ChevronLeft />上一页
          </button>
          <span
            >{{ offset / limit + 1 }} /
            {{ Math.ceil(result.total / limit) }}</span
          >
          <button
            :disabled="busy || offset + limit >= result.total"
            class="outline"
            @click="load(offset + limit)"
          >
            下一页<ChevronRight />
          </button>
        </div>
      </div>
    </template>
    <template v-else>
      <div class="flow">
        <button class="outline back" @click="back">
          <ArrowLeft />返回记录
        </button>
        <h2>
          第 {{ row.ordinal }} 站 · {{ row.location_code }} ·
          {{ row.task_name }}
        </h2>
        <span class="state" :class="record?.state || row.state">{{
          labels[record?.state || row.state]
        }}</span>
        <span class="grow" />
        <a
          v-if="!active && record?.state === 'accepted'"
          :href="'/api/v1/iq/runs/' + row.run_id + '/export'"
          ><Download />下载 IQ H5</a
        >
        <a
          v-else-if="
            !active &&
            (record?.state === 'rejected' || record?.state === 'pending_review')
          "
          :href="'/api/v1/iq/runs/' + row.run_id + '/export?research=true'"
          ><Download />仅供研究的 H5</a
        >
      </div>
      <p>
        {{ row.project_name }} / {{ row.job_name }} · 计划 V{{
          row.plan_revision
        }}
        · {{ time(row.created_at) }}
      </p>
      <template v-if="record">
        <div class="evidence">
          <div>
            <strong
              >{{ row.device_name }} · {{ row.center_hz / 1e6 }} MHz ·
              {{ record.snapshot.preflight.sample_rate_hz / 1e6 }} MSa/s</strong
            >
            <p v-for="rx in record.snapshot.station.rx" :key="rx.role">
              {{ rx.role }} · {{ rx.xyz_m.join(" / ") }} m · {{ rx.reference }}
            </p>
            <small
              >{{ s31Readout(readout, row.profile) || row.profile }} ·
              <template v-if="active"
                >{{ row.tx_device_name || "参考板" }} 发射 · 已归档
                {{ record.segments.length }} / 2 路</template
              >
              <template v-else-if="pending">{{ pending }}</template>
              <template v-else
                >{{ valid.length }} / {{ row.rounds }} 轮完整</template
              >
            </small>
          </div>
          <div>
            <strong>审核记录</strong>
            <p v-if="!record.reviews.length">暂无人工审核结论</p>
            <div v-for="r in record.reviews" :key="r.created_at">
              <p>
                {{ row.reviewer_name || r.operator_id }} ·
                {{ labels[r.decision] }} · {{ time(r.created_at) }}
              </p>
              <p class="note">{{ r.note || "未填写批注" }}</p>
            </div>
          </div>
        </div>
        <IQWirelessEvidence
          v-if="pending"
          :state="record.state"
          :segments="record.segments"
          :recovery="record.recovery"
        />
        <p v-if="record.state !== 'accepted'" class="notice">
          此组尚未通过人工验收。{{
            record.state === "pending_review" &&
            (!active || verification.canAccept)
              ? "请在采集站次页复核。"
              : ""
          }}
          {{ record.error || "" }}
        </p>
        <p
          v-if="
            row.readout === 'iqw1' ||
            record.snapshot.preflight.readout === 'iqw1'
          "
          class="notice"
        >
          无线监听试验 · 桥接
          {{
            record.snapshot.bridge_device_name ||
            row.bridge_device_name ||
            "未记录"
          }}。窗外有管理通信，采样静默未验证。
        </p>
        <p
          v-if="!active && !record.snapshot.preflight.order_verified"
          class="notice"
        >
          I/Q 分量顺序未标定。<template v-if="!pending"
            >波形按 {{ record.snapshot.preflight.order }} 试读，频谱方向待核验。
          </template>
        </p>
        <details>
          <summary>归档编号与校验信息</summary>
          <p>采样档位 {{ row.profile }}</p>
          <p>录制 {{ row.run_id }}</p>
          <p>Package {{ row.package_id }}</p>
          <p v-if="record.snapshot.previous_run_id">
            前次录制 {{ record.snapshot.previous_run_id }}
          </p>
          <p>计划摘要 {{ record.plan_hash }}</p>
          <p v-if="selected">
            第 {{ selected.round_no }} 轮 SHA-256 {{ selected.metadata.sha256 }}
          </p>
        </details>
        <IQAnchorRun
          v-if="
            active &&
            !['queued', 'recording', 'stopping'].includes(record.state)
          "
          :key="record.run_id"
          :state="record.state"
          :run-id="record.run_id"
          :segments="record.segments"
          :lanes="record.snapshot.lanes"
          :transmission="record.transmission"
          :verification="verification"
          :disabled="busy"
          :recovery="record.recovery"
        />
        <IQSegmentIssues
          v-if="!active"
          :state="record.state"
          :segments="record.segments"
          :recovery="record.recovery"
          :readout="readout"
        />
        <div v-if="valid.length" class="flow">
          <label class="round"
            >波形回放
            <select v-model.number="round" @change="waveform">
              <option v-for="s in valid" :key="s.round_no" :value="s.round_no">
                第 {{ s.round_no }} 轮
              </option>
            </select>
          </label>
          <span v-if="chart"
            >{{ chart.sample_count.toLocaleString() }} 对 ·
            {{ chart.duration_ms.toFixed(3) }} ms · CRC32
            {{ chart.crc32 }}</span
          >
        </div>
        <p v-else-if="!pending && !active">此组尚无可回放的 IQ 段。</p>
        <p
          v-for="w in selected?.quality.warnings.filter(
            (s) => !s.includes('分量顺序未标定'),
          )"
          :key="w"
          class="notice"
        >
          {{ w }}
        </p>
      </template>
      <p v-if="busy" role="status">正在读取 IQ 记录…</p>
      <p v-if="error" role="alert">{{ error }}</p>
      <IQPlots v-if="chart" :data="chart" />
    </template>
  </section>
</template>

<style scoped>
.iq-catalog {
  flex: 1;
  min-height: 0;
  overflow: auto;
  overscroll-behavior: contain;
  padding: 20px 24px 32px;
  overflow-wrap: anywhere;
}
.iq-catalog > * + * {
  margin-top: 14px;
}
.flow,
.search,
.round,
a {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 10px;
}
.filters {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr)) minmax(130px, 0.7fr) minmax(
      250px,
      1.4fr
    );
  align-items: end;
  gap: 12px;
}
.search {
  flex-wrap: nowrap;
}
.search input {
  flex: 1;
}
.search button {
  min-height: 42px;
}
.entry {
  display: grid;
  width: 100%;
  white-space: normal;
  text-align: left;
  grid-template-columns:
    minmax(150px, 1fr) minmax(0, 1.8fr) minmax(0, 1.3fr)
    auto 18px;
  gap: 15px;
  padding: 14px 10px;
  border-bottom: 1px solid var(--line);
  border-radius: 0;
}
.entry > span {
  min-width: 0;
}
.entry small {
  display: block;
  margin-top: 3px;
}
.state {
  padding: 3px 10px;
  background: var(--soft);
  color: var(--action);
  border-radius: 16px;
  white-space: nowrap;
}
.accepted {
  color: var(--success);
  background: var(--success-bg);
}
.rejected,
.interrupted,
.incomplete,
[role="alert"] {
  color: var(--bad);
  background: var(--bad-bg);
}
.pending_review,
.notice {
  color: var(--warm);
  background: var(--warn-bg);
}
.notice,
[role="alert"] {
  padding: 9px 12px;
  border-radius: 8px;
}
.evidence {
  display: grid;
  grid-template-columns: 1fr 1fr;
  background: var(--soft);
  border-radius: 10px;
  gap: 14px;
  padding: 14px;
}
.note {
  white-space: pre-wrap;
  color: var(--ink);
}
.pages {
  justify-content: center;
  padding-top: 16px;
}
.empty {
  text-align: center;
  padding: 48px 12px;
}
.round select {
  width: auto;
}
summary {
  color: var(--action);
  cursor: pointer;
}
a svg {
  width: 17px;
  height: 17px;
}
@media (max-width: 1000px) {
  .filters {
    grid-template-columns: repeat(4, minmax(0, 1fr));
  }
  .search {
    grid-column: 1/-1;
  }
}
@media (max-width: 720px) {
  .iq-catalog {
    padding: 14px;
  }
  .filters {
    grid-template-columns: repeat(2, minmax(0, 1fr));
    gap: 8px;
  }
  .entry {
    grid-template-columns: 1fr auto 18px;
    gap: 4px 8px;
    padding: 14px 2px;
  }
  .entry > span:nth-child(-n + 3) {
    grid-column: 1;
  }
  .entry .state {
    grid-column: 2;
    grid-row: 1;
  }
  .entry > svg {
    grid-column: 3;
    grid-row: 1;
  }
  .evidence {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
