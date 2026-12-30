<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef } from "vue";
import { ArrowLeft, ChevronRight, RefreshCw } from "lucide-vue-next";
import { api, who } from "./api";
import type { Device } from "./planning";
import type { IQRadio, Schedule } from "./IQSchedule.vue";
import IQStation from "./IQStation.vue";

const filters = {
  all: "全部",
  active: "进行中",
  pending_review: "待复核",
  rejected: "仅拒收",
  remaining: "未完成",
  accepted: "已通过",
  skipped: "已跳过",
};
type Scope = keyof typeof filters;
const states: Record<string, string> = {
  unstarted: "未采",
  queued: "等待设备",
  recording: "接收中",
  stopping: "停止中",
  pending_review: "待复核",
  rejected: "已拒收",
  incomplete: "不完整",
  interrupted: "已中断",
  accepted: "已通过",
};
type Link = { plan_version_id: string; station_id: string };
type Item = Link & {
  ordinal: number;
  task_name: string;
  points: string;
  center_hz: number;
  rounds: number;
  required: boolean;
  state: string;
  bucket: Scope;
  source: "listen" | "scheduled";
  data_path: string;
};
type Page = {
  project_id: string;
  scene_version_id: string;
  job_id: string;
  project_name: string;
  job_name: string;
  items: Item[];
  counts: Record<Scope, number>;
  total: number;
  offset: number;
};
type Detail = Link & {
  job_name: string;
  ordinal: number;
  skip_reason?: string;
  task: {
    job_id: string;
    kind: string;
    active_plan_version_id: string;
    name: string;
    radio: IQRadio;
  };
  tx_sites?: Record<string, { code: string; xyz_m: number[] }>;
};
type Anchor = {
  schedule: Schedule;
  station: string;
  site?: string;
  leaderModel?: string;
};

const props = defineProps<{ job: string; plan?: string; station?: string }>();
const emit = defineEmits<{ exit: [entry: Page] }>();
const home = "#iq-queue/" + props.job;
const path = (item: Link) =>
  home + "/" + item.plan_version_id + "/" + item.station_id;
function navigate(item: Link) {
  location.hash = path(item);
}
const page = shallowRef<Page>(),
  detail = shallowRef<Detail>(),
  anchor = shallowRef<Anchor>();
const active = computed(() => detail.value?.task.radio.source === "scheduled");
const error = ref(""),
  pending = ref(false),
  scope = ref<Scope>("all");
const size = 12;
const key = "iq-queue:" + who.value?.operator_id + ":" + props.job;
let request: AbortController | undefined,
  timer = 0;

function remember(value: Page) {
  // Only a list filter and page offset survive navigation. Never save a
  // preflight, checkbox, command, or decision in browser storage.
  try {
    sessionStorage.setItem(key, JSON.stringify([scope.value, value.offset]));
  } catch {}
}
function resume() {
  try {
    const [filter, offset] = JSON.parse(sessionStorage.getItem(key) ?? "[]");
    if (
      typeof filter === "string" &&
      Object.hasOwn(filters, filter) &&
      Number.isSafeInteger(offset) &&
      offset >= 0 &&
      offset <= 2147483647
    )
      return load(filter as Scope, offset);
  } catch {}
  return load("all", 0);
}
function cancel() {
  window.clearTimeout(timer);
  request?.abort();
}
function read<T>(url: string, signal: AbortSignal) {
  return api<T>(url, undefined, "GET", undefined, signal);
}
async function focus(signal: AbortSignal) {
  // Resolve the same version and station after a reload. A retired link must
  // not fall back to another station, even when its ordinal or UE is identical.
  const site = await read<Detail>("stations/" + props.station, signal);
  const task = site.task;
  if (
    site.station_id !== props.station ||
    site.plan_version_id !== props.plan ||
    task.job_id !== props.job ||
    task.kind !== "iq" ||
    task.active_plan_version_id !== props.plan ||
    !["listen", "scheduled"].includes(task.radio?.source)
  )
    throw Error("站次与当前 IQ Job 或计划版本不符，请返回队列重新选择。");
  if (task.radio.source === "scheduled" && !site.skip_reason) {
    const [schedule, devices] = await Promise.all([
      read<Schedule>(
        "iq/plans/" + props.plan + "/stations?station_id=" + site.station_id,
        signal,
      ),
      read<{ items: Device[] }>("devices", signal),
    ]);
    const station = schedule.items[0];
    if (
      schedule.items.length !== 1 ||
      station.station_id !== site.station_id ||
      station.plan_version_id !== site.plan_version_id ||
      station.skip_reason ||
      station.ordinal !== site.ordinal ||
      !/^[a-f0-9]{64}$/.test(schedule.plan_hash)
    )
      throw Error("已发布排程与站次不一致，请返回队列重新选择。");
    signal.throwIfAborted();
    anchor.value = {
      schedule,
      station: site.station_id,
      site: site.tx_sites?.[task.radio.tx_slots[0]?.bs]?.code,
      leaderModel: devices.items.find(
        (d) => d.device_id === task.radio.sync.leader,
      )?.model,
    };
  }
  signal.throwIfAborted();
  detail.value = site;
}
async function load(filter = scope.value, offset = page.value?.offset ?? 0) {
  cancel();
  const op = new AbortController();
  request = op;
  pending.value = true;
  error.value = "";
  try {
    if (props.station) return await focus(op.signal);
    const data = await read<Page>(
      "iq/jobs/" +
        props.job +
        "/queue?scope=" +
        filter +
        "&offset=" +
        offset +
        "&limit=" +
        size,
      op.signal,
    );
    op.signal.throwIfAborted();
    if (data.job_id !== props.job || !Array.isArray(data.items))
      throw Error("当前队列已变化，请重新加载。");
    page.value = data;
    scope.value = filter;
    remember(data);
    if (data.counts.active && !document.hidden)
      timer = window.setTimeout(() => load(), 3000);
  } catch (e) {
    if (!op.signal.aborted) {
      error.value = (e as Error).message;
      page.value = undefined;
    }
  } finally {
    if (request === op) pending.value = false;
  }
}
function visibility() {
  if (props.station) return;
  if (document.hidden) window.clearTimeout(timer);
  else void load();
}
onMounted(() => {
  document.addEventListener("visibilitychange", visibility);
  if (props.station) void load();
  else void resume();
});
onUnmounted(() => {
  cancel();
  document.removeEventListener("visibilitychange", visibility);
});
</script>

<template>
  <main class="planning field">
    <div class="flow heading">
      <a v-if="station" :href="home"><ArrowLeft />返回现场队列</a>
      <button v-else-if="page" class="link" @click="emit('exit', page)">
        <ArrowLeft />返回采集计划
      </button>
      <h1>{{ station ? "IQ 现场站次" : "IQ 现场队列" }}</h1>
      <span v-if="page">{{ page.project_name }} · {{ page.job_name }}</span>
      <span v-if="detail">{{ detail.job_name }}</span>
      <button
        v-if="!station"
        class="outline refresh"
        :disabled="pending"
        @click="load()"
      >
        <RefreshCw />刷新队列
      </button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="pending && !page" role="status">正在核对已发布的站次…</p>
    <template v-if="page">
      <section class="paper stack" aria-label="队列进度">
        <div class="flow">
          <h2>
            通过 {{ page.counts.accepted || 0 }} / {{ page.counts.all }} 组
          </h2>
          <progress
            aria-label="已通过的配置组数"
            :max="page.counts.all || 1"
            :value="page.counts.accepted || 0"
          />
          <small>每站每项配置按最新一次录制统计，含可选和跳过的配置。</small>
        </div>
        <div class="flow tabs" aria-label="按状态筛选">
          <button
            type="button"
            v-for="(label, bucket) in filters"
            :key="bucket"
            :class="scope === bucket ? 'on' : 'outline'"
            :aria-pressed="scope === bucket"
            @click="load(bucket, 0)"
          >
            {{ label }} {{ page.counts[bucket] || 0 }}
          </button>
        </div>
        <p v-if="scope === 'rejected'">
          只列出最新一次被拒收的配置。请在同站复核完成后选择「补采拒收」。仅兼容的有线单板监听支持连续补采。
        </p>
        <p v-else-if="scope === 'pending_review'">
          进入站次逐组查看波形与证据，再由人工复核。队列不会自动通过或拒收。
        </p>
        <small v-else
          >打开或刷新只读取进度。未完成包括未采、中断和不完整的记录。是否可采以站次内的设备核验为准。</small
        >
      </section>
      <section class="paper list" aria-label="站次配置" :aria-busy="pending">
        <p v-if="!page.items.length">当前筛选下没有配置。</p>
        <a
          v-for="item in page.items"
          :key="item.station_id"
          :href="path(item)"
          class="entryLink"
        >
          <b class="point">第 {{ item.ordinal }} 站 · {{ item.points }}</b>
          <span class="config"
            >{{ item.task_name }}
            <small
              >{{
                item.source === "scheduled"
                  ? "主动排程"
                  : item.data_path === "wireless"
                    ? "无线监听"
                    : "有线监听"
              }}
              · {{ item.center_hz / 1e6 }} MHz · {{ item.rounds }} 轮{{
                item.required ? "" : " · 可选"
              }}</small
            >
          </span>
          <b :class="['state', item.bucket]">{{
            item.bucket === "skipped" ? "已跳过" : states[item.state]
          }}</b>
          <ChevronRight aria-hidden="true" />
        </a>
        <div v-if="page.total > size" class="flow pages">
          <button
            class="outline"
            :disabled="pending || !page.offset"
            @click="load(scope, page.offset - size)"
          >
            上一页
          </button>
          <span
            >{{ Math.floor(page.offset / size) + 1 }} /
            {{ Math.ceil(page.total / size) }} 页</span
          >
          <button
            class="outline"
            :disabled="pending || page.offset + size >= page.total"
            @click="load(scope, page.offset + size)"
          >
            下一页
          </button>
        </div>
      </section>
    </template>
    <details open v-if="detail" class="paper">
      <summary>
        第 {{ detail.ordinal }} 站 · {{ detail.task.name }} ·
        {{ detail.task.radio.center_hz / 1e6 }} MHz ·
        {{ detail.task.radio.capture.rounds }} 轮
      </summary>
      <p v-if="detail.skip_reason" class="issue">
        已跳过 · {{ detail.skip_reason }}
      </p>
      <template v-else>
        <p>打开页面只恢复查看位置。开始新录制仍需核验设备并确认实际位置。</p>
        <template v-if="anchor">
          <p v-for="(point, id) in detail.tx_sites" :key="id">
            BS {{ point.code }} · {{ point.xyz_m.join(" / ") }} m
          </p>
          <p v-for="r in anchor.schedule.items[0].rx" :key="r.role">
            {{ r.role }} · {{ r.device_name }} · {{ r.code }} ·
            {{ r.xyz_m.join(" / ") }} m
          </p>
          <p
            v-if="
              anchor.schedule.readout !== 'anchor' ||
              detail.task.radio.capture.rounds !== 1
            "
            class="issue"
          >
            {{ anchor.schedule.reason || "当前排程仅供查看，未开放主动发射。" }}
          </p>
        </template>
        <IQStation
          v-if="
            !active ||
            (anchor?.schedule.readout === 'anchor' &&
              detail.task.radio.capture.rounds === 1)
          "
          :pinned="detail.station_id"
          :plan="detail.plan_version_id"
          :radio="detail.task.radio"
          :anchor="anchor"
          @navigate="navigate"
        />
      </template>
    </details>
  </main>
</template>

<style scoped>
.field {
  gap: 14px;
  overflow-wrap: anywhere;
}
.heading {
  gap: 8px 14px;
}
.heading h1 {
  font-size: 22px;
}
.refresh {
  margin-left: auto;
}
.tabs {
  gap: 8px;
}
progress {
  accent-color: var(--accent);
  max-width: 100%;
}
.entryLink {
  display: grid;
  grid-template-columns: minmax(120px, 1fr) minmax(0, 2fr) auto auto;
  align-items: center;
  gap: 8px 18px;
  color: var(--ink);
  min-height: 66px;
  text-decoration: none;
  padding: 10px 4px;
}
.entryLink + .entryLink,
.pages {
  border-top: 1px solid var(--line);
}
.entryLink:hover {
  background: var(--soft);
}
.point,
.entryLink svg,
.active {
  color: var(--accent);
}
.entryLink small {
  display: block;
}
.state {
  font-size: 13px;
  color: var(--secondary);
}
.state.active {
  color: var(--accent);
}
.state.rejected,
[role="alert"] {
  color: var(--bad);
}
.state.pending_review {
  color: var(--warm);
}
.state.accepted {
  color: var(--success);
}
.pages {
  justify-content: center;
  padding-top: 10px;
}
details p,
summary {
  margin-bottom: 9px;
}
summary {
  font-weight: 600;
  cursor: pointer;
}
@media (max-width: 620px) {
  .field .paper {
    padding: 13px;
  }
  .field h1 {
    font-size: 19px;
  }
  .tabs button,
  .heading button {
    padding: 4px 8px;
  }
  .entryLink {
    grid-template-columns: minmax(0, 1fr) auto auto;
    gap: 4px 8px;
  }
  .config {
    grid-row: 2;
    grid-column: 1/-1;
  }
}
</style>
