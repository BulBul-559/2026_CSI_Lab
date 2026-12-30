<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, shallowRef, watch } from "vue";
import { Pause, Play, Radio, Square } from "lucide-vue-next";
import { api, who } from "./api";
import IQPlots, { type IQResult } from "./IQPlots.vue";

type Option = {
  device_id: string;
  profile: string;
  model: string;
  label: string;
  center_hz: number;
  sample_rate_hz: number;
  sample_count: number;
};
type Ticket = {
  observation_id: string;
  expires_at: number;
  preflight: Pick<Option, "sample_count" | "sample_rate_hz" | "center_hz"> & {
    application: string;
    order: string;
    order_verified: boolean;
    board: string;
  };
};
type Observation = Omit<Ticket, "expires_at"> & {
  device_id: string;
  state: "queued" | "observing" | "stopping" | "ended" | "failed";
  deadline: number;
  started_at: number;
  duration_s: number;
  lease_until: number;
  error: string | null;
  recovery: string | null;
  completed_at?: number;
  sequence: number;
  gap_ms?: number | null;
  drain_ms?: number | null;
  preview?: IQResult;
};
type Status = {
  options: Option[];
  server_ms: number;
  observation: Observation | null;
};
const prefix = "iq/observe";
const local = computed(
  () =>
    !!who.value?.local &&
    ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname),
);
const options = ref<Option[]>([]),
  selected = ref(""),
  duration = ref(60);
const choice = computed(() =>
  options.value.find((o) => key(o) === selected.value),
);
const ticket = ref<Ticket>(),
  state = shallowRef<Observation>(),
  frame = shallowRef<Observation>(),
  shown = ref(0);
const active = computed(
  () =>
    !!state.value &&
    ["queued", "observing", "stopping"].includes(state.value.state),
);
const runningHere = ref(""),
  pending = ref(false),
  paused = ref(false),
  error = ref(""),
  readError = ref(""),
  now = ref(0),
  loaded = ref(false);
const ending = computed(
  () =>
    state.value &&
    (state.value.state === "stopping" ||
      Math.min(state.value.deadline, state.value.lease_until) <= now.value),
);
const remaining = computed(() =>
  state.value
    ? Math.max(
        0,
        Math.ceil(
          (Math.min(state.value.deadline, state.value.lease_until) -
            now.value) /
            1000,
        ),
      )
    : 0,
);
const titles = {
  queued: "等待设备",
  observing: "逐段观测",
  stopping: "正在释放",
  ended: "已结束",
  failed: "已中断",
};
const key = (o: Option) => [o.device_id, o.profile, o.center_hz].join(".");
const milliseconds = (o: Pick<Option, "sample_count" | "sample_rate_hz">) =>
  ((1000 * o.sample_count) / o.sample_rate_hz).toFixed(4);
const unseen = computed(() =>
  Math.max(0, (state.value?.sequence ?? 0) - shown.value),
);
const deviceName = computed(
  () =>
    options.value.find((o) => o.device_id === state.value?.device_id)?.label,
);
let foreground = false,
  timer = 0,
  clock = 0,
  offset = 0;
let request: AbortController | undefined,
  readAgain = false;
watch(
  [selected, duration],
  () => {
    ticket.value = undefined;
  },
  { flush: "sync" },
);

function current(controller: AbortController) {
  return (
    foreground && !document.hidden && local.value && controller === request
  );
}
function tick() {
  now.value = Date.now() + offset;
  if (ending.value && runningHere.value === state.value?.observation_id)
    runningHere.value = "";
  if (ticket.value && ticket.value.expires_at <= now.value) {
    ticket.value = undefined;
    error.value = "确认时间已过，请重新核验设备。";
  }
}
function interrupt() {
  window.clearTimeout(timer);
  const previous = request;
  request = undefined;
  readAgain = false;
  previous?.abort();
}
function begin() {
  interrupt();
  request = new AbortController();
  return request;
}
async function send<T>(
  controller: AbortController,
  path: string,
  data?: unknown,
) {
  // A hung endpoint must not queue requests behind it. Never replay a POST.
  const timeout = window.setTimeout(
    () => controller.abort(),
    data === undefined ? 7000 : 12000,
  );
  try {
    return await api<T>(
      prefix + path,
      data,
      undefined,
      undefined,
      controller.signal,
    );
  } catch (e) {
    if (controller.signal.aborted)
      throw new Error(
        data === undefined
          ? "读取观测状态超时。"
          : "命令回执超时，结果未确认。",
      );
    throw e;
  } finally {
    window.clearTimeout(timeout);
  }
}
function display(row: Observation | undefined) {
  const changed = state.value?.observation_id !== row?.observation_id;
  // A restarted Hub may retain the failed row but has lost the volatile preview.
  const lostPreview =
    !changed && row && row.sequence < (state.value?.sequence ?? 0);
  if (lostPreview) runningHere.value = "";
  if (changed && state.value) error.value = "";
  if (changed || lostPreview) {
    frame.value = undefined;
    shown.value = 0;
    paused.value = false;
  }
  if (!row) {
    state.value = undefined;
    return;
  }
  ticket.value = undefined;
  const { preview, ...status } = row;
  state.value = status;
  if (paused.value || !row.sequence) return;
  if (!preview) {
    // "after" is a sequence number local to the old session. A new short
    // observation may already have ended and have a smaller last sequence.
    if (changed || lostPreview) readAgain = true;
    return;
  }
  const pre = row.preflight;
  if (
    !preview.verified ||
    preview.order !== pre.order ||
    preview.sample_count !== pre.sample_count ||
    preview.rate_hz !== pre.sample_rate_hz ||
    preview.center_hz !== pre.center_hz
  ) {
    frame.value = undefined;
    throw new Error("预览与当前采样档位不符，请重新核对。");
  }
  if (!frame.value || row.sequence > frame.value.sequence) {
    shown.value++;
    frame.value = row;
  }
}
async function refresh() {
  if (!foreground || document.hidden || !local.value) return;
  if (request) {
    readAgain = true;
    return;
  }
  const controller = begin();
  const query =
    "?picture=" + !paused.value + "&after=" + (frame.value?.sequence ?? 0);
  let renewing = false;
  try {
    const result = await send<Status>(controller, query);
    if (!current(controller)) return;
    readError.value = "";
    loaded.value = true;
    offset = result.server_ms - Date.now();
    tick();
    options.value = result.options;
    if (!choice.value)
      selected.value = options.value.length ? key(options.value[0]) : "";
    const row = result.observation;
    display(row ?? undefined);
    if (
      !row ||
      row.observation_id !== runningHere.value ||
      !active.value ||
      ending.value
    ) {
      runningHere.value = "";
      return;
    }
    if (row.lease_until < row.deadline && row.lease_until - now.value < 8000) {
      renewing = true;
      const result = await send<{ lease_until: number }>(
        controller,
        "/" + row.observation_id + "/lease",
        {},
      );
      if (!current(controller)) return;
      if (
        !Number.isSafeInteger(result.lease_until) ||
        result.lease_until > row.deadline ||
        result.lease_until <= now.value
      )
        throw new Error("续租回执无效。");
      state.value = { ...state.value!, lease_until: result.lease_until };
    }
  } catch (e) {
    if (!current(controller)) return;
    runningHere.value = "";
    ticket.value = undefined;
    if (renewing)
      error.value = (e as Error).message + " 已停止自动续租，请核对观测状态。";
    else readError.value = (e as Error).message + " 观测状态未更新。";
  } finally {
    if (current(controller)) {
      request = undefined;
      if (readAgain || active.value || runningHere.value)
        timer = window.setTimeout(refresh, readAgain ? 0 : 1200);
    }
  }
}
async function act<T>(
  path: string,
  data: unknown,
  accept?: (result: T) => void,
) {
  if (!foreground || document.hidden || !local.value || pending.value) return;
  const controller = begin();
  pending.value = true;
  error.value = "";
  ticket.value = undefined;
  try {
    const result = await send<T>(controller, path, data);
    if (current(controller)) accept?.(result);
  } catch (e) {
    if (current(controller)) error.value = (e as Error).message;
  } finally {
    if (current(controller)) {
      request = undefined;
      pending.value = false;
      await refresh();
    }
  }
}
function prepare() {
  const o = choice.value;
  if (!o || active.value || runningHere.value || readError.value) return;
  act<Ticket>(
    "/prepare",
    {
      device_id: o.device_id,
      profile: o.profile,
      center_hz: o.center_hz,
      duration_s: duration.value,
    },
    (row) => {
      ticket.value = row;
      tick();
    },
  );
}
function start() {
  tick();
  const id = ticket.value?.observation_id;
  if (!id || active.value || readError.value) return;
  act<{ observation_id: string }>(
    "/" + id + "/start",
    { confirmed: true },
    (result) => {
      if (result.observation_id !== id)
        throw new Error("启动回执与本次预检不符。");
      paused.value = false;
      runningHere.value = id;
    },
  );
}
function stop() {
  const id = state.value?.observation_id;
  if (!id || !active.value || ending.value) return;
  runningHere.value = "";
  act("/" + id + "/stop", {});
}
function togglePicture() {
  paused.value = !paused.value;
  if (!paused.value) refresh();
}
function leave() {
  foreground = false;
  if (pending.value)
    error.value = "页面离开时命令回执尚未确认，请核对观测状态。";
  pending.value = false;
  runningHere.value = "";
  ticket.value = undefined;
  loaded.value = false;
  interrupt();
  window.clearInterval(clock);
}
function enter() {
  if (foreground || document.hidden || !local.value) return;
  foreground = true;
  tick();
  clock = window.setInterval(tick, 1000);
  refresh();
}
function visibility() {
  if (document.hidden) leave();
  else enter();
}
function offline() {
  if (!foreground) return;
  leave();
  readError.value = "已断开连接，观测状态未更新。";
}
function retry() {
  if (foreground) refresh();
  else enter();
}
watch(
  () => [who.value?.client_id, who.value?.operator_id, local.value] as const,
  (next, old) => {
    if (next.every((v, i) => v === old[i])) return;
    leave();
    display(undefined);
    selected.value = "";
    options.value = [];
    error.value = readError.value = "";
    enter();
  },
  { flush: "sync" },
);
onMounted(() => {
  window.addEventListener("pagehide", leave);
  window.addEventListener("pageshow", enter);
  window.addEventListener("offline", offline);
  window.addEventListener("online", enter);
  document.addEventListener("visibilitychange", visibility);
  enter();
});
onUnmounted(() => {
  leave();
  window.removeEventListener("pagehide", leave);
  window.removeEventListener("pageshow", enter);
  window.removeEventListener("offline", offline);
  window.removeEventListener("online", enter);
  document.removeEventListener("visibilitychange", visibility);
});
</script>
<template>
  <section class="paper stack" aria-label="IQ 临时观测">
    <div class="flow">
      <h2>IQ 临时观测</h2>
      <small>单板有线接收 · 独立快照 · 不归档</small>
    </div>
    <small v-if="!local"
      >临时观测仅限 PC-A 本机管理入口。此处可以回放已提供的文件。</small
    >
    <small v-else-if="loaded && !active && !options.length"
      >本机尚无已通过有线验收的 IQ 档位，可在下方打开原始段。</small
    >
    <form
      v-else-if="
        loaded && !active && !runningHere && options.length && !readError
      "
      class="stack"
      @submit.prevent="prepare"
    >
      <div class="flow">
        <label
          >接收板与快照档位<select v-model="selected" :disabled="pending">
            <option v-for="o in options" :key="key(o)" :value="key(o)">
              {{ o.label }} · {{ o.model }} · {{ o.center_hz / 1e6 }} MHz ·
              {{ milliseconds(o) }} ms
            </option>
          </select></label
        >
        <label
          >最长观测时间（秒）<input
            type="number"
            v-model.number="duration"
            min="1"
            max="600"
            required
            :disabled="pending"
        /></label>
        <button :disabled="pending || !choice" class="outline">
          <Radio />核验设备
        </button>
      </div>
      <div v-if="ticket" class="flow">
        <span
          >{{ ticket.preflight.board }} · 当前
          {{ ticket.preflight.application.toUpperCase() }} ·
          {{ ticket.preflight.order
          }}{{ ticket.preflight.order_verified ? "" : " 顺序未标定" }}</span
        >
        <small
          >仅监听，必要时自动重启进入 IQ，正常结束后恢复原应用。请在
          {{ Math.max(0, Math.ceil((ticket.expires_at - now) / 1000)) }}
          秒内确认。</small
        >
        <button
          type="button"
          class="primary"
          :disabled="pending"
          @click="start"
        >
          <Play />确认并开始观测
        </button>
      </div>
    </form>
    <small v-if="local && !loaded && !readError">正在核对观测状态…</small>
    <template v-if="local && state">
      <div class="flow" role="status">
        <strong>{{
          readError || !loaded
            ? "上次状态"
            : active && ending
              ? "等待回读与释放"
              : titles[state.state]
        }}</strong>
        <span
          ><template v-if="deviceName">{{ deviceName }} · </template
          >{{ state.preflight.board }} ·
          {{ state.preflight.center_hz / 1e6 }} MHz ·
          {{ state.preflight.sample_rate_hz / 1e6 }} MSa/s · 每段
          {{ milliseconds(state.preflight) }} ms · {{ state.preflight.order
          }}{{ state.preflight.order_verified ? "" : " 顺序未标定" }}</span
        >
        <small
          >已读 {{ state.sequence }} 段 · 失败 {{ state.error ? 1 : 0 }} 次 ·
          增益由固件控制</small
        >
      </div>
      <div v-if="active" class="flow">
        <progress
          :max="state.duration_s"
          :value="Math.max(0, (now - state.started_at) / 1000)"
          aria-label="观测进度"
        />
        <span v-if="!ending && loaded && !readError"
          >{{
            runningHere
              ? "最长剩余 " +
                Math.max(0, Math.ceil((state.deadline - now) / 1000))
              : "当前租约剩余 " + remaining
          }}
          秒</span
        >
        <button
          class="outline"
          :disabled="pending || !loaded"
          @click="togglePicture"
        >
          <Play v-if="paused" /><Pause v-else />{{
            paused ? "继续显示" : "暂停画面"
          }}
        </button>
        <button
          class="outline"
          :disabled="pending || ending || !loaded"
          @click="stop"
        >
          <Square />停止观测并释放
        </button>
      </div>
      <small v-if="active"
        >{{
          runningHere
            ? "暂停画面会继续采样。切到后台或断线后不再续租，返回后仅查看。"
            : "本页仅查看状态，不会自动续租。"
        }}
        租约最长 12 秒，到期停止新增快照，等当前段回读结束再释放。</small
      >
      <small v-if="state.recovery === 'confirmed'">已恢复原应用</small>
      <p v-if="state.error" role="alert">
        {{ state.error }} · 请重新核验设备状态
      </p>
      <div class="stack picture" v-if="frame?.preview || paused">
        <div v-if="paused || unseen" class="flow">
          <strong v-if="paused">画面已暂停</strong>
          <span v-if="unseen"
            >本页未显示 {{ unseen }} 段预览，{{
              paused ? "恢复时只取最新段。" : "仅显示最新段。"
            }}</span
          >
        </div>
        <div class="flow" v-if="frame?.preview">
          <span
            >第 {{ frame.sequence }} 段 ·
            {{
              frame.completed_at
                ? new Date(frame.completed_at).toLocaleTimeString() + " 完成"
                : "完成时间未知"
            }}</span
          >
          <span v-if="frame.sequence === 1">首段，无前段</span>
          <span v-else
            >距第 {{ frame.sequence - 1 }} 段的估算空隙
            {{
              frame.gap_ms == null ? "未知" : frame.gap_ms.toFixed(3) + " ms"
            }}</span
          >
          <span
            >回读耗时
            {{
              frame.drain_ms == null
                ? "未知"
                : frame.drain_ms.toFixed(1) + " ms"
            }}</span
          >
          <span>{{ frame.preview.quality.rms_dbfs.toFixed(2) }} dBFS</span>
          <small>CRC32 已核对 · 各段独立显示，间隙不补齐</small>
        </div>
        <small v-if="unseen"
          >未显示的预览不计作采样丢失。空隙按相邻采样段估算，不跨段累加。</small
        >
      </div>
      <p class="issue" v-if="frame?.preview?.quality.warnings.length">
        {{ frame.preview.quality.warnings.join(" · ") }}
      </p>
      <button
        class="outline"
        v-if="paused && !active && state.sequence > 0"
        :disabled="!loaded"
        @click="togglePicture"
      >
        显示最后一段
      </button>
    </template>
    <div v-if="readError && local" class="flow">
      <p role="alert">{{ readError }}</p>
      <button class="outline" :disabled="pending" @click="retry">
        刷新观测状态
      </button>
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
  </section>
  <IQPlots v-if="local && frame?.preview" :data="frame.preview" />
</template>
<style scoped>
.picture {
  background: var(--soft);
  border-radius: 8px;
  padding: 12px;
  gap: 8px;
  font-variant-numeric: tabular-nums;
}
.picture strong {
  color: var(--accent);
}
section {
  min-width: 0;
  overflow-wrap: anywhere;
}
form .flow {
  align-items: end;
}
label {
  min-width: 0;
  max-width: 100%;
}
select,
input {
  height: 43px;
  max-width: 100%;
}
[role="alert"] {
  color: var(--bad);
}
@media (max-width: 800px) {
  section {
    padding: 14px;
  }
  label {
    width: 100%;
  }
}
</style>
