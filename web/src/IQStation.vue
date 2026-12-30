<script setup lang="ts">
import { computed, ref, onMounted, onUnmounted, shallowRef, watch } from "vue";
import { api, who } from "./api";
import type { IQRadio, Schedule } from "./IQSchedule.vue";
import IQAnchorRun, {
  type AnchorLane,
  type AnchorSegment,
  type AnchorRecovery,
  type AnchorTransmission,
} from "./IQAnchorRun.vue";
import { useAnchorDecode, type AnchorDecode } from "./iqAnchorDecode";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import IQVisit, { type VisitStep } from "./IQVisit.vue";
import IQSegmentIssues, {
  type SegmentEvidence,
  type CaptureRecovery,
  hasReadoutReceipt,
  s31Readout,
} from "./IQSegmentIssues.vue";
import IQWirelessEvidence, {
  wirelessPending,
  type WirelessRecovery,
} from "./IQWirelessEvidence.vue";

type Station = {
  station_id: string;
  ordinal: number;
  rx: {
    role: string;
    code: string;
    xyz_m: number[];
    device_id: string;
    device_name: string;
  }[];
  latest?: { run_id: string } | null;
};
type Status = {
  run_id: string;
  station_id: string;
  plan_version_id: string;
  state: string;
  version: number;
  rounds: number;
  segments: (SegmentEvidence & AnchorSegment)[];
  snapshot?: {
    lanes?: AnchorLane[];
    preflight?: { readout?: string; profile?: string };
  };
  recovery?: WirelessRecovery & CaptureRecovery & AnchorRecovery;
  transmission?: AnchorTransmission;
  decode?: AnchorDecode;
  reviews?: { note: string }[];
  error?: string;
};
type Bridge = {
  bridge_device_id?: string;
  bridge_device_name?: string;
};
type Check = Bridge & {
  confirmation_id: string;
  expires_at: number;
  plan_hash: string;
  station_id: string;
  rounds: number;
  bytes_per_round: number;
  preflight?: {
    readout?: string;
    experimental?: boolean;
    board: string;
    profile: string;
    application: string;
    center_hz: number;
    sample_rate_hz: number;
    sample_count: number;
    order?: string;
    order_verified?: boolean;
    physical_id: string;
    bridge_mac?: string;
    bridge_boot_id?: string;
    silence_verified?: boolean;
  };
};
const labels: Record<string, string> = {
  queued: "等待设备",
  recording: "正在接收",
  stopping: "正在停止",
  pending_review: "待复核",
  accepted: "已通过",
  rejected: "已拒收",
  interrupted: "已中断",
  incomplete: "未完成",
};
const props = defineProps<{
  plan: string;
  radio: IQRadio;
  pinned?: string;
  anchor?: {
    schedule: Schedule;
    station: string;
    site?: string;
    leaderModel?: string;
  };
}>();
const emit = defineEmits<{
  locked: [value: boolean];
  navigate: [item: VisitStep];
}>();
const active = computed(() => props.radio.source === "scheduled");
const wireless = computed(() =>
  [props.radio.control_path, props.radio.data_path].includes("wireless"),
);
// Match the Hub's local-admin scope for hardware operations. Review and
// playback are available to paired terminals, including a phone on the LAN.
const canControl = computed(
  () =>
    !!who.value?.local &&
    ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname),
);
// A visit stays anchored at the expanded plan. Each configuration in the
// visit owns a different station and a separate history of retakes.
const steps = shallowRef<VisitStep[]>([]),
  revision = ref(0),
  recordStation = ref("");
const configuration = computed(() =>
  steps.value.find((s) => s.station_id === recordStation.value),
);
const list = ref<
    Bridge &
      Pick<
        Schedule,
        "tx_device_id" | "tx_device_name" | "tx_site_code" | "slots_us"
      > & {
        items: Station[];
        plan_hash: string;
        available: boolean;
        readout?: string | null;
        reason?: string;
      }
  >(),
  current = ref(""),
  check = ref<Check>(),
  confirmed = ref(false),
  transmission = ref(false),
  management = ref(false),
  uncertain = ref(false),
  busy = ref(false),
  error = ref(""),
  run = ref<Status>(),
  chart = shallowRef<IQResult>(),
  round = ref(1),
  note = ref("");
const verification = useAnchorDecode(run, busy);
const canAcceptAnchor = computed(
  () =>
    active.value &&
    props.radio.sync.required === "same_event" &&
    verification.canAccept,
);
const selected = computed(() =>
  list.value?.items.find((s) => s.station_id === current.value),
);
// A published wireless plan can be viewed on an older Hub. Only an explicit
// iqw1 route in the current station response may enable a radio preflight.
const eligible = computed(() => {
  const data = list.value,
    p = props.radio,
    station = selected.value;
  if (!station || data?.available !== true || data.reason) return false;
  if (active.value) {
    const tx = data.tx_device_id,
      slots = p.tx_slots;
    return (
      data.readout === "anchor" &&
      props.anchor?.station === station.station_id &&
      data.plan_hash === props.anchor.schedule.plan_hash &&
      !!tx &&
      !!data.tx_device_name &&
      !!props.anchor.site &&
      props.anchor.site === data.tx_site_code &&
      p.control_path === "wired" &&
      p.data_path === "wired" &&
      !p.bridge &&
      !data.bridge_device_id &&
      p.center_hz === 2462000000 &&
      p.capture.mode === "snapshot" &&
      p.capture.rounds === 1 &&
      p.capture.interval === "after_drain" &&
      p.capture.interval_us === 0 &&
      p.sync.method === "radio_ref" &&
      p.sync.leader === tx &&
      (!("tx_origin" in p.sync) ||
        (p.sync.tx_origin === "reference_callback" &&
          props.anchor.leaderModel === "S31" &&
          p.rx.every((r) => r.profile === "c5-iq8-20m-179456"))) &&
      ["same_event", "aligned"].includes(p.sync.required) &&
      p.rx.length === 2 &&
      station.rx.length === 2 &&
      new Set([tx, ...p.rx.map((r) => r.device)]).size === 3 &&
      p.rx.every(
        (r) =>
          ["c5-iq8-20m-179456", "s31-iq8-20m-179456"].includes(r.profile) &&
          station.rx.some(
            (row) => row.role === r.role && row.device_id === r.device,
          ),
      ) &&
      slots.length >= 1 &&
      slots.length <= 2 &&
      data.slots_us?.length === slots.length &&
      slots.every(
        (s, i) =>
          s.device === tx &&
          s.bs === slots[0].bs &&
          s.start_us === data.slots_us?.[i] &&
          s.count === 1 &&
          s.frame === "test-he20" &&
          !s.jitter_us,
      )
    );
  }
  if (data.readout === "anchor") return false;
  if (!wireless.value) return !data.bridge_device_id && data.readout !== "iqw1";
  return (
    data.readout === "iqw1" &&
    !!p.bridge &&
    p.bridge === data.bridge_device_id &&
    p.data_path === "wireless" &&
    p.control_path === "wireless" &&
    p.source === "listen" &&
    p.silence === "window" &&
    p.sync.method === "free" &&
    p.sync.required === "none" &&
    !p.sync.leader &&
    !p.tx_slots.length &&
    p.center_hz === 2462000000 &&
    (!p.frequencies_hz?.length ||
      (p.frequencies_hz.length === 1 && p.frequencies_hz[0] === p.center_hz)) &&
    p.capture.mode === "snapshot" &&
    p.capture.rounds === 1 &&
    p.capture.interval === "after_drain" &&
    p.capture.interval_us === 0 &&
    p.rx.length === 1 &&
    p.rx[0].profile === "c5-iq8-20m-179456" &&
    p.rx[0].device !== p.bridge &&
    station.rx.length === 1 &&
    station.rx[0].device_id === p.rx[0].device
  );
});
function matches(token: Check) {
  if (
    !eligible.value ||
    token.station_id !== current.value ||
    token.plan_hash !== list.value?.plan_hash ||
    !token.confirmation_id
  )
    return false;
  const pre = token.preflight;
  if (active.value)
    return (
      Number.isSafeInteger(token.expires_at) &&
      token.rounds === 1 &&
      token.bytes_per_round === 717824 &&
      pre?.readout === "anchor" &&
      pre.experimental === true &&
      pre.center_hz === 2462000000 &&
      pre.sample_count === 179456 &&
      pre.sample_rate_hz === 20000000 &&
      pre.order === "QI" &&
      pre.order_verified === false
    );
  if (pre?.readout === "anchor") return false;
  if (!wireless.value)
    return pre?.readout !== "iqw1" && !token.bridge_device_id;
  return (
    token.bridge_device_id === props.radio.bridge &&
    token.rounds === 1 &&
    token.bytes_per_round === 358912 &&
    Number.isSafeInteger(token.expires_at) &&
    pre?.readout === "iqw1" &&
    pre.experimental === true &&
    pre.board === "C5" &&
    pre.application === "csi" &&
    pre.profile === props.radio.rx[0].profile &&
    pre.center_hz === props.radio.center_hz &&
    pre.sample_count === 179456 &&
    pre.sample_rate_hz === 20000000 &&
    pre.silence_verified === false &&
    /^[a-f0-9]{12}$/.test(pre.bridge_mac || "") &&
    /^[a-f0-9]{16}$/.test(pre.bridge_boot_id || "") &&
    /^[a-f0-9]{12}$/.test(pre.physical_id) &&
    pre.physical_id !== pre.bridge_mac
  );
}
let approvalGeneration = 0;
function clearApproval() {
  approvalGeneration++;
  transmission.value = management.value = confirmed.value = false;
  check.value = undefined;
}
watch(
  [canControl, () => who.value?.client_id, () => who.value?.operator_id],
  clearApproval,
);
watch(check, (token, _, cleanup) => {
  if (!(active.value || wireless.value || props.pinned) || !token) return;
  const expiry = window.setTimeout(
    () => {
      clearApproval();
      error.value = active.value
        ? "发射核验已过期，请重新确认并核验设备。"
        : "核验已过期，请重新确认并核验设备。";
    },
    Math.max(0, token.expires_at - Date.now()),
  );
  cleanup(() => window.clearTimeout(expiry));
});
type Entry = { run_id: string; state: string; created_at: number };
const past = ref<Entry[]>([]),
  cursor = ref<string | null>(null);
const readout = computed(
  () => run.value?.snapshot?.preflight?.readout ?? list.value?.readout,
);
const mode = computed(() =>
  s31Readout(readout.value, run.value?.snapshot?.preflight?.profile),
);
const pending = computed(
  () => run.value && wirelessPending(readout.value, run.value.state),
);
const viewable = computed(() =>
  pending.value || active.value
    ? []
    : run.value?.segments?.filter(
        (s) =>
          !s.error && hasReadoutReceipt(s, readout.value, run.value?.recovery),
      ) || [],
);
watch(run, (result) => {
  if (!result) return;
  const entry = past.value.find((h) => h.run_id === result.run_id);
  if (entry) entry.state = result.state;
});
const latest = computed(
  () => !run.value || past.value[0]?.run_id === run.value.run_id,
);
const groupRunning = computed(
  () =>
    steps.value.length > 1 &&
    steps.value.some((s) => isRunning(s.latest?.state)),
);
const single = computed(() =>
  active.value
    ? !!selected.value && props.anchor?.station === current.value
    : steps.value.length === 1 &&
      recordStation.value === current.value &&
      configuration.value?.plan_version_id === props.plan &&
      configuration.value.latest?.run_id === run.value?.run_id,
);
const reviewable = computed(() => {
  if (active.value)
    return (
      single.value &&
      latest.value &&
      run.value?.state === "pending_review" &&
      !verification.blocked
    );
  const snapshot = configuration.value?.latest;
  return (
    latest.value &&
    !groupRunning.value &&
    configuration.value?.plan_version_id === run.value?.plan_version_id &&
    run.value?.state === "pending_review" &&
    snapshot?.run_id === run.value.run_id &&
    snapshot.version === run.value.version &&
    snapshot.state === run.value.state
  );
});
async function history(more = false) {
  const page = await api(
    "iq/stations/" +
      recordStation.value +
      "/runs" +
      (more && cursor.value ? "?before=" + cursor.value : ""),
  );
  past.value = more ? [...past.value, ...page.items] : page.items;
  cursor.value = page.next_cursor;
}
function clearRecord() {
  clearApproval();
  chart.value = run.value = undefined;
  note.value = "";
}
function clearHistory() {
  clearRecord();
  past.value = [];
  cursor.value = null;
}
async function reopen(id: string) {
  clearRecord();
  await status(id);
}
async function openGroup(item: VisitStep) {
  if (props.pinned && item.station_id !== props.pinned) {
    emit("navigate", item);
    return;
  }
  clearHistory();
  recordStation.value = item.station_id;
  await history();
  if (!item.latest || past.value[0]?.run_id !== item.latest.run_id) {
    revision.value++;
    throw Error("该组已产生新录制，请刷新进度后重新选择。");
  }
  await status(item.latest.run_id);
}
function isRunning(state?: string) {
  return ["queued", "recording", "stopping"].includes(state || "");
}
const running = computed(() => isRunning(run.value?.state));
watch([busy, running], () => {
  if (active.value) emit("locked", busy.value || running.value);
});
const container = ref<HTMLElement>();
const disclosed = ref(false);
let disclosure: HTMLDetailsElement | null = null;
function invalidateHidden() {
  disclosed.value = !document.hidden && !!disclosure?.open;
  if (!disclosed.value) clearApproval();
}
let timer = 0,
  disposed = false;
onUnmounted(() => {
  disposed = true;
  document.removeEventListener("visibilitychange", invalidateHidden);
  disclosure?.removeEventListener("toggle", invalidateHidden);
  window.clearTimeout(timer);
});
async function action(fn: () => Promise<void>) {
  if (busy.value || disposed) return;
  busy.value = true;
  window.clearTimeout(timer);
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
    if (!disposed && running.value && !error.value)
      timer = window.setTimeout(
        () => action(() => status(run.value!.run_id)),
        1000,
      );
  }
}
async function preview() {
  chart.value = undefined;
  if (!viewable.value.some((s) => s.round_no === round.value)) return;
  chart.value = await api(
    "iq/runs/" + run.value!.run_id + "/preview?round_no=" + round.value,
  );
}
async function status(id: string) {
  const result = await api<Status>("iq/runs/" + id);
  const plan =
    recordStation.value === current.value
      ? props.plan
      : configuration.value?.plan_version_id;
  if (
    result.run_id !== id ||
    result.station_id !== recordStation.value ||
    result.plan_version_id !== plan
  ) {
    clearRecord();
    throw Error("录制与所选配置不符，请刷新站次。");
  }
  run.value = result;
  if (pending.value) chart.value = undefined;
  if (
    !running.value &&
    latest.value &&
    (configuration.value?.latest?.run_id !== result.run_id ||
      configuration.value.latest.version !== result.version)
  )
    revision.value++;
  if (!running.value && viewable.value.length && !chart.value) {
    round.value = viewable.value[0]!.round_no;
    await preview();
  }
}
async function select(id: string) {
  clearHistory();
  uncertain.value = false;
  steps.value = [];
  current.value = recordStation.value = id;
  revision.value++;
  await history();
  const last = past.value[0];
  if (last) await status(last.run_id);
}
async function refresh() {
  clearApproval();
  const data = await api(
    "iq/plans/" +
      props.plan +
      "/stations" +
      (props.pinned ? "?station_id=" + props.pinned : ""),
  );
  if (
    props.pinned &&
    (data.items?.length !== 1 ||
      data.items[0].station_id !== props.pinned ||
      data.items[0].plan_version_id !== props.plan ||
      data.items[0].skip_reason)
  ) {
    list.value = undefined;
    clearHistory();
    throw Error("当前计划或站次已变化，请返回现场队列重新选择。");
  }
  if (props.anchor) {
    list.value = undefined;
    const site = data.items?.find(
      (s: Station) => s.station_id === props.anchor?.station,
    );
    if (
      !site ||
      site.skip_reason ||
      site.plan_version_id !== props.plan ||
      data.plan_hash !== props.anchor.schedule.plan_hash ||
      data.readout !== "anchor"
    )
      throw Error("本站排程已变化，请重新打开计划。");
    list.value = data;
    await select(site.station_id);
    return;
  }
  list.value = data;
  const focus =
    data.items.find((s: Station) => s.station_id === current.value) ||
    data.items.find((s: Station) => s.latest) ||
    data.items[0];
  if (focus) await select(focus.station_id);
}
onMounted(() => {
  disclosure = container.value?.closest("details") ?? null;
  invalidateHidden();
  document.addEventListener("visibilitychange", invalidateHidden);
  disclosure?.addEventListener("toggle", invalidateHidden);
  if (!props.anchor) return action(refresh);
  list.value = props.anchor.schedule;
  return action(() => select(props.anchor!.station));
});
async function prepare() {
  if (
    !canControl.value ||
    document.hidden ||
    !disclosure?.open ||
    !single.value ||
    !eligible.value ||
    uncertain.value ||
    (active.value && !transmission.value) ||
    (wireless.value && !management.value)
  )
    return;
  clearApproval();
  const generation = approvalGeneration;
  const token = await api<Check>("iq/stations/" + current.value + "/prepare", {
    plan_hash: list.value!.plan_hash,
    ...(wireless.value && { management_confirmed: true }),
    ...(active.value && { transmission_confirmed: true }),
  });
  if (
    disposed ||
    !canControl.value ||
    document.hidden ||
    !disclosure?.open ||
    generation !== approvalGeneration
  )
    return;
  if (!matches(token))
    throw Error("预检回执与本站计划或设备路径不符，请刷新站次。");
  check.value = token;
}
async function start() {
  const token = check.value;
  if (
    !canControl.value ||
    document.hidden ||
    !disclosure?.open ||
    !single.value ||
    !token ||
    !confirmed.value ||
    (active.value && !transmission.value) ||
    !matches(token) ||
    uncertain.value
  )
    return;
  clearApproval();
  if (
    (active.value || wireless.value || props.pinned) &&
    Date.now() >= token.expires_at
  )
    throw Error("核验已过期，请重新确认并核验设备。");
  uncertain.value = active.value || wireless.value;
  const r = await api("iq/stations/" + current.value + "/start", {
    confirmation_id: token.confirmation_id,
    plan_hash: token.plan_hash,
    position_confirmed: true,
    ...(wireless.value && { management_confirmed: true }),
    ...(active.value && { transmission_confirmed: true }),
  });
  if (active.value && !r?.run_id) throw Error("未收到录制编号。");
  uncertain.value = false;
  chart.value = undefined;
  note.value = "";
  run.value = r;
  past.value.unshift({ ...r, created_at: Date.now() });
  await status(r.run_id);
}
async function update(decision?: string) {
  if (active.value && decision === "accepted" && !canAcceptAnchor.value) return;
  if (decision ? !reviewable.value : !canControl.value) return;
  const r = run.value!;
  const path = "iq/runs/" + r.run_id;
  try {
    await api(
      path + (decision ? "/review" : "/stop"),
      decision ? { decision, note: note.value.trim() } : {},
      "POST",
      r.version,
    );
    await status(r.run_id);
  } catch (e) {
    if (decision) {
      // Never replay an ambiguous write. Require a fresh selection instead.
      clearRecord();
      revision.value++;
      throw Error((e as Error).message + " 请刷新站次并核对审核结果。");
    }
    throw e;
  }
}
</script>
<template>
  <section
    ref="container"
    class="stack station"
    :aria-label="active ? '双收试验控制' : undefined"
  >
    <div class="flow">
      <strong v-if="active"
        >第 {{ selected?.ordinal }} 站 · 单轮双收试验</strong
      >
      <strong v-else-if="pinned && selected"
        >第 {{ selected.ordinal }} 站 · 接收位置</strong
      >
      <label v-else-if="list"
        >IQ 站次
        <select
          :disabled="busy || running"
          :value="current"
          @change="
            action(() => select(($event.target as HTMLSelectElement).value))
          "
        >
          <option
            v-for="s in list.items"
            :key="s.station_id"
            :value="s.station_id"
          >
            第 {{ s.ordinal }} 站 · {{ s.rx.map((r) => r.code).join(" / ") }}
          </option>
        </select>
      </label>
      <button :disabled="busy" @click="action(refresh)">刷新站次</button>
    </div>
    <div v-if="active && selected && eligible && list?.slots_us?.length">
      <strong
        >CH11 · {{ list.tx_device_name }} 发射 · BS
        {{ list.tx_site_code }}</strong
      >
      <p>
        本轮发送 1 个参考帧、3 个标记帧和
        {{ list.slots_us.length }} 个数据帧。数据时隙
        {{ list.slots_us.join("、") }} μs，相对计划采样起点。
      </p>
      <small>两路各采 179,456 对。发射回执与同帧验证分别记录。</small>
    </div>
    <div v-else-if="selected && !active">
      <p v-for="r in selected.rx" :key="r.role">
        {{ r.role }} · {{ r.device_name }} · {{ r.code }} ·
        {{ r.xyz_m.join(" / ") }} m
      </p>
      <p v-if="wireless && list?.bridge_device_name">
        无线桥接 · {{ list.bridge_device_name }}
      </p>
      <p v-if="wireless && list?.readout === 'iqw1'" class="issue">
        CH11 单轮无线监听试验 ·
        窗外有管理通信，采样静默未验证。板卡切换或恢复未确认时，请先核对设备状态。
      </p>
    </div>
    <p v-if="!canControl && !active" role="note">
      请在 PC-A 本机管理入口核验设备、开始或停止 IQ
      采集。此终端可查看进度、回放和复核。
    </p>
    <p role="alert" v-if="error">{{ error }}</p>
    <IQVisit
      v-if="current && !active"
      :key="current"
      :station="current"
      :pinned="!!pinned"
      :labels="labels"
      :can-control="canControl && !wireless && disclosed"
      :disabled="busy || running"
      :revision="revision"
      @loaded="steps = $event"
      @select="(item) => action(() => openGroup(item))"
      @starting="clearHistory"
    />
    <strong
      v-if="run && steps.length > 1 && configuration"
      class="record-context"
    >
      {{ configuration.name }} · {{ configuration.center_hz / 1e6 }} MHz ·
      {{
        latest && configuration.latest?.run_id === run.run_id
          ? "最新录制"
          : "历史录制"
      }}
    </strong>
    <div
      class="flow"
      v-if="past.length && run && past.some((h) => h.run_id === run?.run_id)"
    >
      <label
        >本站录制
        <select
          :disabled="busy || running"
          :value="run.run_id"
          @change="
            action(() => reopen(($event.target as HTMLSelectElement).value))
          "
        >
          <option v-for="item in past" :value="item.run_id" :key="item.run_id">
            {{ new Date(item.created_at).toLocaleString() }} ·
            {{ labels[item.state] }}
          </option>
        </select>
      </label>
      <button
        v-if="cursor"
        :disabled="busy || running"
        @click="action(() => history(true))"
      >
        加载更早的记录
      </button>
    </div>
    <template v-if="run">
      <div class="flow">
        <strong role="status">{{ labels[run.state] || run.state }}</strong>
        <span v-if="mode">{{ mode }}</span>
        <span v-if="active">已归档 {{ run.segments?.length || 0 }} / 2 路</span>
        <span v-else-if="pending">{{ pending }}</span>
        <span v-else-if="!running"
          >{{ viewable.length }} / {{ run.rounds }} 轮可回放</span
        >
        <span v-else
          >已归档 {{ run.segments?.length || 0 }} / {{ run.rounds }} 轮</span
        >
        <button
          v-if="running && !groupRunning"
          :disabled="!canControl || busy || run.state === 'stopping'"
          @click="action(() => update())"
        >
          停止接收
        </button>
      </div>
      <IQWirelessEvidence
        v-if="pending"
        :state="run.state"
        :segments="run.segments"
        :recovery="run.recovery"
      />
      <p v-if="run.error" role="alert">{{ run.error }}</p>
      <IQAnchorRun
        v-if="active && !running"
        :key="run.run_id"
        :state="run.state"
        :run-id="run.run_id"
        :segments="run.segments"
        :lanes="run.snapshot?.lanes"
        :transmission="run.transmission"
        :verification="verification"
        :disabled="busy"
        :recovery="run.recovery"
      />
      <IQSegmentIssues
        v-if="!active"
        :state="run.state"
        :segments="run.segments"
        :recovery="run.recovery"
        :readout="readout"
      />
      <p v-if="run.reviews?.[0]?.note">审核批注 · {{ run.reviews[0].note }}</p>
      <div class="flow" v-if="!running && viewable.length">
        <label
          >波形回放<select
            v-model.number="round"
            :disabled="busy"
            @change="action(preview)"
          >
            <option v-for="s in viewable" :key="s.round_no" :value="s.round_no">
              第 {{ s.round_no }} 轮
            </option>
          </select></label
        >
        <a
          v-if="run.state === 'accepted'"
          :href="'/api/v1/iq/runs/' + run.run_id + '/export'"
          >下载 IQ H5</a
        >
        <a
          v-else-if="['pending_review', 'rejected'].includes(run.state)"
          :href="'/api/v1/iq/runs/' + run.run_id + '/export?research=true'"
          >研究导出 · 未通过审核</a
        >
      </div>
      <IQPlots v-if="chart" :data="chart" />
      <div class="flow" v-if="reviewable">
        <label
          >审核批注<input
            maxlength="300"
            v-model="note"
            placeholder="记录异常或拒收理由"
        /></label>
        <button
          v-if="!active || canAcceptAnchor"
          class="primary"
          :disabled="busy || (!active && !chart)"
          @click="action(() => update('accepted'))"
        >
          通过本组
        </button>
        <button :disabled="busy" @click="action(() => update('rejected'))">
          拒收本组
        </button>
      </div>
      <p
        v-else-if="
          run.state === 'pending_review' &&
          !busy &&
          steps.length &&
          !groupRunning
        "
        role="note"
      >
        复核状态已变化，请刷新站次后重新选择记录。
      </p>
    </template>
    <template
      v-if="
        list && single && latest && !running && run?.state !== 'pending_review'
      "
    >
      <p v-if="uncertain" class="issue">
        {{
          active ? "发射启动结果未确认" : "无线启动结果未确认"
        }}。请刷新站次核对录制状态，勿重复提交。
      </p>
      <p v-else-if="!eligible">
        {{
          list.reason ||
          (active
            ? "本站发射条件未核对通过，请检查设备绑定和已发布排程。"
            : wireless
              ? "本站无线监听尚未获准，请检查计划和已登记的桥接路径。"
              : "本机暂未启用此采样档位")
        }}
      </p>
      <div v-else-if="selected" class="stack">
        <div v-if="active && !check && canControl" class="stack">
          <label class="flow">
            <input v-model="transmission" type="checkbox" :disabled="busy" />
            允许本轮 CH11 参考帧、3 个标记帧和指定时隙数据帧，先核验设备
          </label>
          <div>
            <button :disabled="!transmission || busy" @click="action(prepare)">
              核验双收设备
            </button>
          </div>
        </div>
        <div v-else-if="wireless && !check && canControl" class="stack">
          <label class="flow">
            <input v-model="management" type="checkbox" :disabled="busy" />
            允许通过桥接板发送 CH11 管理帧核验设备
          </label>
          <div>
            <button :disabled="!management || busy" @click="action(prepare)">
              核验无线设备
            </button>
          </div>
        </div>
        <div v-else-if="!wireless && !active">
          <button :disabled="!canControl || busy" @click="action(prepare)">
            {{
              run?.state === "rejected"
                ? "核验设备并准备补采"
                : "核验本站 IQ 设备"
            }}
          </button>
        </div>
        <template v-if="check && canControl">
          <div v-if="active" class="stack">
            <strong
              >设备已核验，仅执行本站一次。接收板按需重启切换应用，结束后请核对恢复状态。</strong
            >
            <small v-if="radio.sync.tx_origin === 'reference_callback'">
              S31 从参考帧发送回调开始计时，双 C5 接收提前 100 μs。
            </small>
            <label class="flow">
              <input v-model="transmission" type="checkbox" />
              允许 {{ list.tx_device_name }} 本轮在 CH11 发射参考帧、3
              个标记帧和 {{ list.slots_us?.join("、") }} μs 时隙的数据帧
            </label>
          </div>
          <div v-else-if="wireless" class="stack">
            <strong
              >接收板 {{ selected.rx[0].device_name }} · 桥接板
              {{ check.bridge_device_name || list.bridge_device_name }}</strong
            >
            <small
              >桥接板标识末 4 位 {{ check.preflight?.bridge_mac?.slice(-4) }} ·
              启动标识末 8 位
              {{ check.preflight?.bridge_boot_id?.slice(-8) }}</small
            >
            <p>
              接收板将重启进入 IQ，监听一次并无线回读，归档成功后尝试切回
              CSI。切换和回读会发送管理帧，不保证严格静默。
            </p>
          </div>
          <p v-else>
            共 {{ check.rounds }} 轮 · 每轮
            {{ check.bytes_per_round.toLocaleString() }} 字节 ·
            已核验的有线接收板将自动切换应用，成功归档后尝试恢复原模式。
          </p>
          <p
            v-if="
              check.preflight &&
              s31Readout(check.preflight.readout, check.preflight.profile)
            "
          >
            {{ s31Readout(check.preflight.readout, check.preflight.profile) }}。
            <template v-if="check.preflight.readout === 'iqb1'">
              <template v-if="check.preflight.profile === 's31-iq8-20m-8257536'"
                >台架长窗回读曾用约 90 秒。</template
              >
              采样后需逐块校验，回读耗时取决于链路。
            </template>
            停止、失联或恢复未确认时，请核对板卡当前应用。
          </p>
          <label class="flow"
            ><input type="checkbox" v-model="confirmed" />{{
              active
                ? "已核对发射位置、两处接收位置与三块板的接线"
                : wireless
                  ? "已核对位置和两块板，允许切换应用、无线监听一次并回读"
                  : "已核对本站位置与接线"
            }}</label
          >
          <div>
            <button
              class="primary"
              :disabled="busy || !confirmed || (active && !transmission)"
              @click="action(start)"
            >
              {{
                active
                  ? "确认发射并双收一次"
                  : wireless
                    ? "确认并开始无线监听"
                    : "确认并开始 IQ 接收"
              }}
            </button>
          </div>
        </template>
      </div>
    </template>
  </section>
</template>
<style scoped>
.station {
  border-top: 1px solid var(--line);
  margin-top: 12px;
  padding-top: 16px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.station select,
.station input {
  max-width: 100%;
}
[role="alert"] {
  color: var(--bad);
}
</style>
