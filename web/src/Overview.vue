<script setup lang="ts">
import {
  ArrowRight,
  Activity,
  Clock3,
  Database,
  MapPinned,
  RefreshCw,
  Wifi,
  X,
} from "lucide-vue-next";
import { action, api, busy } from "./api";
import { states } from "./devices";
import { titles } from "./joint";
import { useSummaryFeed, type PendingReview } from "./useSummaryFeed";
import ReviewReminder from "./ReviewReminder.vue";

type Link = {
  queue_id: string | null;
  station_id: string | null;
  job_id: string;
  task_name: string;
};
type Hint = {
  id: string;
  stamp: number;
} & (
  | { recycled: true; action: "changed" }
  | (Link & {
      recycled?: false;
      project_name: string;
      job_name: string;
      action: string;
      progress: { completed: number; required: number };
      estimate: {
        groups: number;
        duration_ms: number;
        samples_per_plan: number;
      } | null;
    })
);
type Overview = {
  event_id: number;
  hub_epoch: string;
  summary: {
    completed: number;
    required: number;
    gaps: number;
    pending_packages: number;
    retry: number;
  };
  jobs: {
    job_id: string;
    name: string;
    project_name: string;
    units: number;
    completed: number;
    pending_packages: number;
    gaps: number;
  }[];
  today: {
    date: string;
    zone: string;
    groups: number;
    pairs: number;
    packets: number;
    duration_ms: number;
  };
  storage: {
    bytes: number;
    free: number;
    releases: number;
    recycle_batches: number;
    recycled_bytes: number;
    shared_bytes: number;
  };
  nodes: { name: string; online: boolean }[];
  boards: { name: string; state: keyof typeof states }[];
  reminder: Hint | null;
  pending: PendingReview | null;
  active: (Link & { state: string; run_id: string }) | null;
  recent: {
    run_id: string;
    station_id: string;
    job_name: string;
    ordinal: number;
    updated_at: number;
    status: string;
    state: string;
    channel: number;
    phy: string;
    matched: number | null;
  }[];
};
const {
  data: d,
  failure,
  refresh,
  updating,
} = useSummaryFeed<Overview>(() => "overview", 10000);
const prompt: Record<string, string> = {
  live: "查看当前进度",
  review: "前往复核",
  station: "查看下一站",
  queue: "打开联合队列",
  done: "查看完成情况",
  changed: "选择当前计划",
};
const verdict: Record<string, string> = {
  pending_review: "待复核",
  accepted: "已通过",
  rejected: "待复采",
  incomplete: "不完整",
  collecting: "采集中",
  cancelled: "已取消",
  interrupted: "已中断",
};
function bytes(n: number) {
  if (n < 1024) return n + " B";
  return n >= 2 ** 30
    ? (n / 2 ** 30).toFixed(1) + " GB"
    : n >= 2 ** 20
      ? (n / 2 ** 20).toFixed(1) + " MB"
      : Math.ceil(n / 1024) + " KB";
}
function duration(ms: number) {
  const seconds = Math.ceil(ms / 1000);
  if (seconds < 60) return seconds + " 秒";
  const minutes = Math.ceil(seconds / 60);
  return minutes < 60
    ? minutes + " 分钟"
    : Math.floor(minutes / 60) +
        " 小时" +
        (minutes % 60 ? " " + (minutes % 60) + " 分钟" : "");
}
function open(row: Link) {
  go(row.queue_id ? "queue/" + row.queue_id : "station/" + row.station_id);
}
async function resume(hint: Hint) {
  const snapshot = await refresh();
  if (snapshot?.active || snapshot?.pending) return;
  const latest = snapshot?.reminder;
  if (!latest || latest.id !== hint.id) return;
  if (latest.recycled || latest.action === "changed") location.hash = "";
  else if (latest.action === "done")
    location.hash = "coverage/" + latest.job_id;
  else open(latest);
}
async function openCurrent(id: string, kind: "active" | "pending") {
  const snapshot = await refresh();
  if (kind === "active" && snapshot?.active?.run_id === id)
    open(snapshot.active);
  if (
    kind === "pending" &&
    !snapshot?.active &&
    snapshot?.pending?.package_id === id
  )
    open(snapshot.pending);
}
function hide(hint: Hint) {
  action(async () => {
    await api("overview/hide", { id: hint.id });
    await refresh();
  });
}
function go(hash: string) {
  if (/^(station|queue)\//.test(hash))
    sessionStorage.setItem(
      "field-origin",
      JSON.stringify({ from: location.hash, to: "#" + hash }),
    );
  location.hash = hash;
}
</script>
<template>
  <main class="overview stack">
    <div class="flow">
      <h1>实验总览</h1>
      <span class="grow" /><small
        >{{ d?.today.date }} · {{ d?.today.zone }}</small
      >
      <button class="outline" :disabled="updating" @click="refresh">
        <RefreshCw />刷新
      </button>
    </div>
    <p v-if="failure" class="fault" role="alert">
      {{ failure }} · 等待重新连接
    </p>
    <template v-if="d">
      <section v-if="d.active" class="paper flow notice">
        <Activity /><strong
          >{{ d.active.task_name }} · {{ titles[d.active.state] }}</strong
        ><span class="grow" />
        <button
          class="primary"
          :disabled="updating"
          @click="openCurrent(d.active.run_id, 'active')"
        >
          查看进度<ArrowRight />
        </button>
      </section>
      <ReviewReminder
        v-else-if="d.pending"
        :pending="d.pending"
        :count="d.summary.pending_packages"
        :updating="updating"
        @open="openCurrent($event, 'pending')"
      />
      <section v-else-if="d.reminder" class="paper flow resume">
        <Clock3 />
        <div>
          <small
            >上次任务　{{ new Date(d.reminder.stamp).toLocaleString() }}</small
          >
          <h2 v-if="d.reminder.recycled">上次任务已移入回收站，请重新选择</h2>
          <template v-else>
            <h2>
              {{ d.reminder.project_name }} · {{ d.reminder.job_name }} ·
              {{ d.reminder.task_name || "未命名任务" }}
            </h2>
            <span v-if="d.reminder.progress.required"
              >通过 {{ d.reminder.progress.completed }} /
              {{ d.reminder.progress.required }} 组</span
            >
            <span v-else>无必采项</span>
            <small v-if="d.reminder.estimate">
              剩余 {{ d.reminder.estimate.groups }} 组预计
              {{ duration(d.reminder.estimate.duration_ms) }} · 按各计划最近
              {{ d.reminder.estimate.samples_per_plan }}
              组估算，含静置到封存，不含换站、连接和人工审核
            </small>
            <span v-if="d.reminder.action === 'changed'">
              · 原计划已失效，请重新选择</span
            >
          </template>
        </div>
        <span class="grow" />
        <button
          class="primary"
          @click="resume(d.reminder)"
          :disabled="updating"
        >
          {{ prompt[d.reminder.action] }}<ArrowRight />
        </button>
        <button
          v-if="d.reminder.action !== 'live'"
          class="icon"
          aria-label="隐藏本次任务提醒"
          :disabled="busy"
          @click="hide(d.reminder)"
        >
          <X />
        </button>
      </section>
      <div class="metrics">
        <section class="paper">
          <h3><MapPinned />配置覆盖</h3>
          <b v-if="d.summary.required"
            >{{ d.summary.completed }} / {{ d.summary.required }}</b
          >
          <b v-else>无必采项</b>
          <small v-if="d.summary.required"
            >可补采 {{ d.summary.gaps }} 格 · 待复采 {{ d.summary.retry }} 格 ·
            待审 {{ d.summary.pending_packages }} 组</small
          >
          <small v-else>待审 {{ d.summary.pending_packages }} 组</small>
        </section>
        <section class="paper">
          <h3><Clock3 />今日封存</h3>
          <b>{{ d.today.groups }} 组</b>
          <small
            >{{ d.today.pairs }} 对 · 单路 {{ d.today.packets }} 包 · 累计
            {{ (d.today.duration_ms / 60000).toFixed(1) }} 分钟</small
          >
        </section>
        <section class="paper">
          <h3><Database />归档与发布</h3>
          <b>{{ bytes(d.storage.bytes) }}</b>
          <small
            >剩余 {{ bytes(d.storage.free) }} · 已发布
            {{ d.storage.releases }} 份 H5</small
          >
          <small v-if="d.storage.recycle_batches">
            已含回收站独占 {{ bytes(d.storage.recycled_bytes) }} ·
            {{ d.storage.recycle_batches }} 批
            <template v-if="d.storage.shared_bytes">
              · 与在用记录共享 {{ bytes(d.storage.shared_bytes) }}</template
            >
          </small>
        </section>
      </div>
      <div class="body">
        <section class="paper stack">
          <h2>采集覆盖</h2>
          <button
            class="job"
            v-for="j in d.jobs"
            :key="j.job_id"
            @click="go('coverage/' + j.job_id)"
          >
            <span
              >{{ j.name }}<small>{{ j.project_name }}</small></span
            >
            <span v-if="j.units"
              >{{ j.completed }} / {{ j.units }} 格
              <small
                >缺口 {{ j.gaps }} · 待审 {{ j.pending_packages }}</small
              ></span
            ><small v-else
              >无必采项<template v-if="j.pending_packages">
                · 待审 {{ j.pending_packages }} 组</template
              ></small
            >
            <ArrowRight />
          </button>
          <div v-if="!d.jobs.length" class="empty">
            <h3>暂无采集任务</h3>
            <button class="outline" @click="go('')">前往采集</button>
          </div>
        </section>
        <section class="paper stack">
          <div class="flow">
            <h2>设备与节点</h2>
            <span class="grow" /><button class="link" @click="go('manage')">
              <Wifi />检查连接
            </button>
          </div>
          <div v-for="n in d.nodes" :key="n.name" class="flow">
            {{ n.name }}<span class="grow" /><strong
              :class="{ online: n.online }"
              >{{ n.online ? "节点在线" : "节点离线" }}</strong
            >
          </div>
          <div v-for="b in d.boards" :key="b.name" class="flow">
            {{ b.name }}<span class="grow" /><strong
              :class="{ online: ['verified', 'detected'].includes(b.state) }"
              >{{ states[b.state] }}</strong
            >
          </div>
        </section>
      </div>
      <section class="paper stack">
        <h2>近期采集</h2>
        <small v-if="!d.recent.length">暂无录制记录</small>
        <button
          class="job"
          v-for="r in d.recent"
          :key="r.run_id"
          @click="go('station/' + r.station_id)"
        >
          <span
            >{{ r.job_name }} · 第 {{ r.ordinal }} 站<small
              >CH {{ r.channel }} · {{ r.phy }} ·
              {{ new Date(r.updated_at).toLocaleString() }}</small
            ></span
          >
          <span>{{
            verdict[r.status] || verdict[r.state] || titles[r.state] || r.state
          }}</span><ArrowRight />
        </button>
      </section>
    </template>
    <small v-else-if="!failure">正在读取工作台…</small>
  </main>
</template>
<style scoped>
.overview {
  max-width: 1210px;
  margin: auto;
  grid-template-columns: minmax(0, 1fr);
  overflow-wrap: anywhere;
}
.metrics,
.body {
  display: grid;
  gap: 14px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.body {
  grid-template-columns: minmax(0, 1.55fr) minmax(280px, 1fr);
  align-items: start;
}
h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  color: var(--secondary);
  font-size: 14px;
}
h3 svg,
.resume > svg {
  width: 21px;
  color: var(--action);
}
b {
  display: block;
  font-size: clamp(22px, 2.4vw, 31px);
  font-variant-numeric: tabular-nums;
  margin: 10px 0;
}
small {
  display: block;
  line-height: 1.65;
}
.resume {
  border-left: 4px solid var(--action);
  background: linear-gradient(115deg, var(--shade), var(--panel) 75%);
}
.resume h2 {
  margin: 4px 0;
}
.job {
  display: grid;
  grid-template-columns: minmax(0, 1fr) auto 20px;
  text-align: left;
  height: auto;
  white-space: normal;
  padding: 12px;
  background: var(--soft);
  min-height: 50px;
  gap: 14px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.job:hover {
  background: var(--shade);
}
.job small {
  font-weight: 400;
}
.online {
  color: var(--success);
}
@media (max-width: 790px) {
  .metrics,
  .body {
    grid-template-columns: minmax(0, 1fr);
  }
  .metrics section {
    display: grid;
    grid-template-columns: minmax(0, 1fr) auto;
    align-items: center;
    gap: 4px;
  }
  .metrics small {
    grid-column: 1/-1;
  }
  .metrics b {
    margin: 0;
  }
  .resume > svg {
    display: none;
  }
  .job {
    gap: 6px;
  }
}
</style>
