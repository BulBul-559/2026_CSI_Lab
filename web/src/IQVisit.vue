<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, watch } from "vue";
import { api, who } from "./api";

export type VisitStep = {
  station_id: string;
  plan_version_id: string;
  name: string;
  center_hz: number;
  profile: string;
  rounds: number;
  reason?: string;
  latest?: {
    run_id: string;
    state: string;
    version: number;
    visit_id?: string | null;
    visit_error?: string;
  } | null;
};
type Visit = {
  visit_hash: string;
  items: VisitStep[];
  remaining: string[];
  rejected: string[];
  waiting_review: string[];
  active_run_id?: string | null;
};
type Confirmation = {
  expires_at: number;
  iqb1_rounds?: number;
  iqb1_short_rounds?: number;
  confirmation_id: string;
  station_ids: string[];
  total_bytes: number;
  rounds: number;
  visit_hash: string;
};
const props = defineProps<{
  station: string;
  pinned?: boolean;
  labels: Record<string, string>;
  canControl: boolean;
  disabled: boolean;
  revision: number;
}>();
const emit = defineEmits<{
  select: [item: VisitStep];
  loaded: [items: VisitStep[]];
  starting: [];
}>();
const path = "iq/stations/" + props.station + "/visit";
const visit = ref<Visit>(),
  busy = ref(false),
  error = ref(""),
  confirmed = ref(false),
  token = ref<Confirmation>();
const mode = ref<"manual" | "batch">("manual"),
  scope = ref<"remaining" | "rejected">("remaining");
const active = computed(() =>
  visit.value?.items.find(
    (s) => s.latest?.run_id === visit.value?.active_run_id && s.latest,
  ),
);
const targets = computed(() => visit.value?.[scope.value] || []);
let generation = 0;
function reset() {
  generation++;
  token.value = undefined;
  confirmed.value = false;
}
watch(
  [
    mode,
    scope,
    () => props.canControl,
    () => who.value?.client_id,
    () => who.value?.operator_id,
  ],
  reset,
);
function onVisibility() {
  if (document.hidden) reset();
  else if (props.pinned && !busy.value) void act(refresh);
}
watch(token, (t, _, cleanup) => {
  if (!t?.expires_at) return;
  const id = window.setTimeout(
    () => {
      reset();
      error.value = "本站核验已过期，请重新核验。";
    },
    Math.max(0, t.expires_at - Date.now()),
  );
  cleanup(() => window.clearTimeout(id));
});
let timer = 0,
  refreshPending = false,
  disposed = false;
onUnmounted(() => {
  disposed = true;
  document.removeEventListener("visibilitychange", onVisibility);
  window.clearTimeout(timer);
});
async function act(fn: () => Promise<void>) {
  if (busy.value || disposed) return;
  window.clearTimeout(timer);
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = (e as Error).message;
    reset();
  } finally {
    busy.value = false;
    if (!disposed && !error.value && (refreshPending || active.value))
      timer = window.setTimeout(() => act(refresh), refreshPending ? 0 : 950);
    refreshPending = false;
  }
}
async function refresh() {
  const data = await api<Visit>(path);
  if (disposed || refreshPending) return;
  if (token.value?.visit_hash !== data.visit_hash) reset();
  if (!visit.value && props.pinned && data.rejected.includes(props.station))
    scope.value = "rejected";
  visit.value = data;
  emit("loaded", data.items);
  if (data.rejected.length && !data.remaining.length) scope.value = "rejected";
  if (!data.rejected.length) scope.value = "remaining";
}
onMounted(() => {
  document.addEventListener("visibilitychange", onVisibility);
  return act(refresh);
});
watch(
  () => props.revision,
  () => {
    reset();
    // A review may finish while an older progress response is in flight.
    if (busy.value) refreshPending = true;
    else act(refresh);
  },
);
function options() {
  return {
    scope: scope.value,
    mode: mode.value,
    visit_hash: visit.value!.visit_hash,
  };
}
async function prepare() {
  if (!props.canControl || document.hidden) return;
  reset();
  const expected = generation;
  const next = await api<Confirmation>(path + "/prepare", options());
  if (
    expected === generation &&
    !disposed &&
    props.canControl &&
    !document.hidden
  )
    token.value = next;
}
async function start() {
  if (
    document.hidden ||
    !props.canControl ||
    !confirmed.value ||
    !token.value ||
    token.value.visit_hash !== visit.value?.visit_hash
  )
    return;
  if (Date.now() >= token.value.expires_at)
    throw Error("本站核验已过期，请重新核验。");
  const confirmation_id = token.value.confirmation_id;
  reset();
  emit("starting");
  await api(path + "/start", {
    ...options(),
    confirmation_id,
    position_confirmed: true,
  });
  await refresh();
}
async function stop() {
  if (!props.canControl) return;
  const r = active.value!.latest!;
  if (r.visit_id) await api(path + "/stop", { visit_id: r.visit_id });
  else await api("iq/runs/" + r.run_id + "/stop", {}, "POST", r.version);
  await refresh();
}
</script>
<template>
  <div class="stack group" v-if="visit && visit.items.length > 1">
    <div class="flow">
      <h3>本站联合采集</h3>
      <span
        >{{ visit.items.length }} 组 · 待复核
        {{ visit.waiting_review.length }} 组</span
      >
      <button :disabled="busy" @click="act(refresh)">刷新进度</button>
    </div>
    <div class="line" v-for="item in visit.items" :key="item.station_id">
      <div>
        <strong>{{ item.name }}</strong>
        <small
          >{{ item.center_hz / 1e6 }} MHz · {{ item.rounds }} 轮 ·
          {{ item.latest ? labels[item.latest.state] : "未采" }}</small
        >
        <p v-if="item.reason || item.latest?.visit_error" class="issue">
          {{ item.reason || item.latest?.visit_error }}
        </p>
      </div>
      <button
        v-if="item.latest && !active"
        :disabled="disabled || busy"
        @click="emit('select', item)"
      >
        {{ item.latest.state === "pending_review" ? "复核本组" : "查看记录" }}
      </button>
    </div>
    <div class="flow" v-if="active">
      <span role="status">正在处理 {{ active.name }}</span>
      <button
        :disabled="!canControl || busy || active.latest?.state === 'stopping'"
        @click="act(stop)"
      >
        停止本站采集
      </button>
    </div>
    <p v-else-if="visit.waiting_review.length">
      请逐组查看波形并审核，所有组复核完成后可集中补采拒收组。
    </p>
    <template
      v-else-if="
        targets.length || visit.remaining.length || visit.rejected.length
      "
    >
      <div class="flow">
        <label
          >本次范围<select v-model="scope" :disabled="!canControl || busy">
            <option value="remaining" :disabled="!visit.remaining.length">
              未完成 · {{ visit.remaining.length }} 组
            </option>
            <option value="rejected" :disabled="!visit.rejected.length">
              补采拒收 · {{ visit.rejected.length }} 组
            </option>
          </select></label
        >
        <label
          >审核方式<select v-model="mode" :disabled="!canControl || busy">
            <option value="manual">逐组审核</option>
            <option value="batch">连续采集，集中复核</option>
          </select></label
        >
        <button
          @click="act(prepare)"
          :disabled="!canControl || disabled || busy || !targets.length"
        >
          核验所选配置
        </button>
      </div>
      <template v-if="token && canControl">
        <p>
          将依次采集
          {{
            token.station_ids
              .map((k) => visit?.items.find((s) => s.station_id === k)?.name)
              .join("、")
          }}
          · 共 {{ token.rounds }} 轮 ·
          {{ (token.total_bytes / 1048576).toFixed(2) }} MiB
        </p>
        <p v-if="token.iqb1_rounds">
          其中 {{ token.iqb1_rounds }} 轮使用 S31 IQB1 分块回读试验。
          <template v-if="token.iqb1_short_rounds"
            >短窗 {{ token.iqb1_short_rounds }} 轮。</template
          >
          <template
            v-if="
              token.iqb1_short_rounds !== undefined &&
              token.iqb1_rounds > token.iqb1_short_rounds
            "
            >长窗
            {{ token.iqb1_rounds - token.iqb1_short_rounds }}
            轮，台架长窗回读曾用约 90 秒。</template
          >
          逐块校验的实际耗时取决于链路。停止、失联或恢复未确认时请核对板卡当前应用。
        </p>
        <label class="flow"
          ><input
            v-model="confirmed"
            type="checkbox"
          />已确认同站位置与采集范围</label
        >
        <div>
          <button
            class="primary"
            :disabled="disabled || !confirmed || busy"
            @click="act(start)"
          >
            开始本站 {{ token.station_ids.length }} 组
          </button>
        </div>
      </template>
    </template>
  </div>
  <p v-if="error" role="alert">{{ error }}</p>
</template>
<style scoped>
.group {
  padding: 14px;
  border-radius: 10px;
  background: var(--soft);
}
.line {
  display: flex;
  justify-content: space-between;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.line small {
  display: block;
}
[role="alert"] {
  color: var(--bad);
}
</style>
