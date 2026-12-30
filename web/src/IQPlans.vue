<script setup lang="ts">
import { computed, ref, onMounted, watch, nextTick } from "vue";
import { Plus, X, Clock3, Radio, RadioTower, Download } from "lucide-vue-next";
import { api, allPages, who, type Site } from "./api";
import type { Job, Device } from "./planning";
import IQStation from "./IQStation.vue";
import IQSchedule, {
  type IQRadio,
  type ScheduleTarget,
} from "./IQSchedule.vue";

type Profile = {
  id: string;
  model: string;
  sample_count: number;
  sample_rate_hz: number;
  center_hz: number[];
};
type Slot = {
  device: string;
  bs: string;
  start_us: number;
  budget_us: number;
  count: number;
  spacing_us: number;
};
type Preview = {
  plan_hash: string;
  common_window_us: number;
  stations: number;
  total_bytes: number;
  rounds: number;
  bytes_per_round: number;
  blockers: string[];
  markers: { id: string; start_us: number; budget_us: number }[];
};
type Saved = {
  task_id: string;
  name: string;
  active_plan_version_id: string;
  radio: IQRadio;
};
type LegacyTiming = { tx_origin?: never; rx_lead_us: 500 };
type CallbackTiming = { tx_origin: "reference_callback"; rx_lead_us: 100 };
type BenchModels =
  | ({ tx_model?: never; rx_models?: never } & LegacyTiming)
  | ({ tx_model: "S31"; rx_models: ["C5", "C5"] } & CallbackTiming)
  | ({ tx_model: "C5"; rx_models: ["C5", "S31"] | ["S31", "C5"] } & (
      LegacyTiming | CallbackTiming
    ));
type BenchReceiver = { role: string; code: string };
type BenchDocument = {
  sha256: string;
  station: BenchModels & {
    plan_version_id: string;
    station_id: string;
    plan_hash: string;
    ordinal: number;
    center_hz: 2462000000;
    sample_count: 179456;
    rx: [BenchReceiver, BenchReceiver];
    slots_us: number[];
  };
};
type BenchReply = {
  available: boolean;
  stations: number;
  reason: string | null;
  document: BenchDocument | null;
};
const props = defineProps<{ job: Job }>();
const emit = defineEmits<{ changed: [job: Job] }>();
const active = props.job.scope.source === "scheduled";
const base = "jobs/" + props.job.job_id;
const devices = ref<Device[]>([]),
  locations = ref<Site[]>([]),
  sites = ref<Site[]>([]),
  profiles = ref<Profile[]>([]);
const title = ref(""),
  center = ref(2462000000),
  rounds = ref(1),
  minDelay = ref(0);
const slots = ref<Slot[]>([]),
  rx = ref<{ device: string; profile: string; location: string }[]>([]);
const sync = ref(active ? "same_event" : "none"),
  s31Callback = ref(false),
  leader = ref(""),
  bridge = ref(""),
  wireless = ref(false);
const sweep = ref(false);
const silence = ref("full_session");
const result = ref<Preview>(),
  busy = ref(false),
  fault = ref(""),
  saved = ref<Saved[]>([]),
  ready = ref(false);
const published = ref("");
const opened = ref(new Set<string>());
const canExport = computed(
  () =>
    active &&
    !!who.value?.local &&
    ["localhost", "127.0.0.1", "[::1]"].includes(location.hostname),
);
const bench = ref<{
  plan: string;
  ordinal: number;
  loading: boolean;
  reason: string;
  file?: BenchDocument;
}>();
const presetUsed = ref(false);
const refNeeded = computed(() => active || sync.value === "trigger");
const stationSequence = computed(() =>
  sweep.value
    ? locations.value
        .filter(
          (p) => !rx.value.slice(1).some((r) => r.location === p.location_id),
        )
        .map((p) => p.location_id!)
    : [rx.value[0]?.location],
);
const centers = computed(() =>
  Array.from(new Set(profiles.value.flatMap((p) => p.center_hz))).sort(
    (a, b) => a - b,
  ),
);
const limits = (device: string) =>
  profiles.value.filter(
    (p) => p.model === devices.value.find((d) => d.device_id === device)?.model,
  );
const label = (id: string) =>
  devices.value.find((d) => d.device_id === id)?.label || id;
const model = (id?: string | null) =>
  devices.value.find((d) => d.device_id === id)?.model;
const s31Timing = computed(
  () => active && (s31Callback.value || model(leader.value) === "S31"),
);
// Keep the explicit choice when an edit invalidates it. Only choosing a
// different topology preset or returning to submission timing clears it.
const timingError = computed(() => {
  if (!s31Callback.value) return "";
  if (!active || model(leader.value) !== "S31")
    return "S31 回调计时需要 S31 担任参考板。";
  if (
    center.value !== 2462000000 ||
    wireless.value ||
    rounds.value !== 1 ||
    minDelay.value !== 0
  )
    return "S31 回调计时仅支持 CH11（2462 MHz）、有线、单轮，最短轮间隔请填 0。";
  if (
    rx.value.length !== 2 ||
    new Set(rx.value.map((r) => r.device)).size !== 2 ||
    !rx.value.every(
      (r) =>
        model(r.device) === "C5" &&
        r.profile === "c5-iq8-20m-179456" &&
        limits(r.device).some(
          (p) =>
            p.id === r.profile &&
            p.sample_count === 179456 &&
            p.sample_rate_hz === 20000000 &&
            p.center_hz.includes(center.value),
        ),
    )
  )
    return "S31 回调计时需两块不同的 C5 接收，均选 20 MSa/s、179456 对。";
  const first = slots.value[0];
  if (
    !first?.bs ||
    slots.value.length > 2 ||
    !slots.value.every(
      (s) => s.device === leader.value && s.bs === first.bs && s.count === 1,
    )
  )
    return "S31 回调计时仅支持参考板在同一 BS 发射 1 至 2 个时隙，每时隙 1 帧。";
  if (
    !slots.value.every(
      ({ start_us: t }, i) =>
        Number.isInteger(t) &&
        (i === 0 ? t >= 2000 && t <= 2500 : t >= 4500 && t <= 6000),
    )
  )
    return "请给标记帧留出间隔，时隙 1 起点应在 2000–2500 μs，时隙 2 起点应在 4500–6000 μs。";
  return "";
});
function addRx() {
  const d = devices.value.find(
    (d) =>
      !rx.value.some((r) => r.device === d.device_id) &&
      !slots.value.some((s) => s.device === d.device_id),
  );
  if (!d) return;
  const p = locations.value.find(
    (p) => !rx.value.some((r) => r.location === p.location_id),
  );
  rx.value.push({
    device: d.device_id,
    profile: limits(d.device_id)[0]?.id || "",
    location: p?.location_id || "",
  });
}
function slot(i: number, device: string, bs: string): Slot {
  return {
    device,
    bs,
    start_us: i === 0 ? 2000 : 4500 + (i - 1) * 1100,
    budget_us: 1000,
    count: 1,
    spacing_us: 500,
  };
}
function addSlot() {
  const i = slots.value.length;
  const first = slots.value[0];
  if ((presetUsed.value || s31Callback.value) && i === 1) {
    slots.value.push(slot(i, first.device, first.bs));
    return;
  }
  const device =
    devices.value.find(
      (d) =>
        !rx.value.some((r) => r.device === d.device_id) &&
        !slots.value.some((s) => s.device === d.device_id),
    )?.device_id ||
    first?.device ||
    "";
  slots.value.push(
    slot(i, device, sites.value[i % sites.value.length]?.tx_site_id || ""),
  );
}
function benchPreset(txModel: "C5" | "S31") {
  const c5 = devices.value.filter((d) => d.model === "C5");
  const s31 = devices.value.find((d) => d.model === "S31");
  const bs = sites.value[0]?.tx_site_id;
  if (!s31 || c5.length < 2 || !bs || locations.value.length < 2) return;
  const tx = txModel === "S31" ? s31 : c5[0];
  const boards = txModel === "S31" ? c5.slice(0, 2) : [c5[1], s31];
  const receivers = [];
  for (const [index, board] of boards.entries()) {
    const profile = limits(board.device_id).find(
      (p) =>
        p.id === board.model.toLowerCase() + "-iq8-20m-179456" &&
        p.sample_count === 179456 &&
        p.sample_rate_hz === 20000000 &&
        p.center_hz.includes(2462000000),
    );
    if (!profile) return;
    receivers.push({
      device: board.device_id,
      profile: profile.id,
      location: locations.value[index].location_id!,
    });
  }
  return { tx: tx.device_id, bs, receivers };
}
const preset = computed(() => benchPreset("S31"));
const mixedPreset = computed(() => benchPreset("C5"));
// Suggested wiring only. Availability is checked at the published station.
const remotePreset = computed(() => {
  const c5 = devices.value.filter((d) => d.model === "C5");
  const via = c5.find((d) => d.firmware_id === 0) ?? c5[0];
  const receiver = c5.find((d) => via && d.device_id !== via.device_id);
  if (!via || !receiver || !locations.value.length) return;
  const profile = limits(receiver.device_id).find(
    (p) => p.id === "c5-iq8-20m-179456" && p.center_hz.includes(2462000000),
  );
  if (profile) return { via, receiver, profile };
});
function useRemotePreset() {
  const p = remotePreset.value;
  if (active || !p) return;
  rx.value = [
    {
      device: p.receiver.device_id,
      location: rx.value[0]?.location || locations.value[0].location_id!,
      profile: p.profile.id,
    },
  ];
  bridge.value = p.via.device_id;
  center.value = 2462000000;
  minDelay.value = 0;
  rounds.value = 1;
  sync.value = "none";
  wireless.value = true;
}
function applyPreset(settings: ReturnType<typeof benchPreset>) {
  if (!active || !settings) return;
  presetUsed.value = true;
  if (model(settings.tx) !== "S31") s31Callback.value = false;
  center.value = 2462000000;
  rounds.value = 1;
  minDelay.value = 0;
  wireless.value = sweep.value = false;
  bridge.value = "";
  leader.value = settings.tx;
  sync.value = "same_event";
  rx.value = settings.receivers.map((r) => ({ ...r }));
  slots.value = [slot(0, settings.tx, settings.bs)];
}
function validModels(station: BenchDocument["station"], radio: IQRadio) {
  if (
    !Array.isArray(station.rx) ||
    station.rx.length !== 2 ||
    radio.rx.length !== 2 ||
    new Set(station.rx.map((r) => r?.role)).size !== 2 ||
    station.center_hz !== 2462000000 ||
    station.center_hz !== radio.center_hz ||
    station.sample_count !== 179456 ||
    !Array.isArray(station.slots_us) ||
    station.slots_us.length !== radio.tx_slots.length ||
    !station.slots_us.every((t, i) => t === radio.tx_slots[i].start_us)
  )
    return false;
  // A mixed station can order its receivers differently from the radio plan.
  const receivers = station.rx.map((r) =>
    radio.rx.find((p) => p.role === r?.role),
  );
  if (
    !receivers.every(
      (r) =>
        r && r.profile === model(r.device)?.toLowerCase() + "-iq8-20m-179456",
    )
  )
    return false;
  const tx = model(radio.sync.leader);
  const models = station.rx_models;
  const callback =
    station.tx_origin === "reference_callback" && station.rx_lead_us === 100;
  const legacy = !("tx_origin" in station) && station.rx_lead_us === 500;
  if (tx === "S31") {
    if (!receivers.every((r) => r?.profile === "c5-iq8-20m-179456"))
      return false;
    if (!("tx_origin" in radio.sync))
      return legacy && !("tx_model" in station) && !("rx_models" in station);
    return (
      radio.sync.tx_origin === "reference_callback" &&
      callback &&
      station.tx_model === "S31" &&
      Array.isArray(models) &&
      models.length === 2 &&
      models.every((m) => m === "C5")
    );
  }
  return (
    tx === "C5" &&
    !("tx_origin" in radio.sync) &&
    (callback || legacy) &&
    station.tx_model === "C5" &&
    Array.isArray(models) &&
    models.length === 2 &&
    models.some((m) => m === "S31") &&
    models.some((m) => m === "C5") &&
    models.every((m, i) => m === model(receivers[i]?.device))
  );
}
async function loadBench(plan: string, target: ScheduleTarget, radio: IQRadio) {
  if (!canExport.value) return;
  if (target.skipped) {
    bench.value = undefined;
    return;
  }
  const { ordinal } = target;
  bench.value = {
    plan,
    ordinal,
    loading: true,
    reason: "",
  };
  const panel = bench.value;
  try {
    const reply = await api<BenchReply>(
      "iq/plans/" + encodeURIComponent(plan) + "/bench?ordinal=" + ordinal,
    );
    const file = reply.document;
    if (!reply.available || !file) {
      panel.reason = reply.reason || "该计划暂不支持台架导出。";
    } else if (
      file.station?.plan_version_id !== plan ||
      file.station.station_id !== target.station_id ||
      file.station.plan_hash !== target.plan_hash ||
      file.station.ordinal !== ordinal ||
      reply.stations !== target.count
    ) {
      panel.reason = "返回的台架计划版本或站次不符，请重新检查。";
    } else if (!validModels(file.station, radio)) {
      panel.reason = "台架计划中的接收机型、顺序或计时参数不符，请重新检查。";
    } else {
      panel.file = file;
    }
  } catch (e) {
    panel.reason = (e as Error).message;
  } finally {
    panel.loading = false;
  }
}
function downloadBench(plan: string, target: ScheduleTarget) {
  const panel = bench.value;
  if (
    !canExport.value ||
    target.skipped ||
    panel?.plan !== plan ||
    !panel.file ||
    panel.file.station.station_id !== target.station_id ||
    panel.file.station.plan_hash !== target.plan_hash ||
    panel.ordinal !== target.ordinal
  )
    return;
  const link = document.createElement("a");
  link.download =
    "iq-bench-" + plan.slice(0, 8) + "-" + panel.ordinal + ".json";
  link.href = URL.createObjectURL(
    new Blob([JSON.stringify(panel.file, null, 2)], {
      type: "application/json",
    }),
  );
  link.click();
  window.setTimeout(() => URL.revokeObjectURL(link.href), 1000);
}
const payload = computed(() => {
  const stations = stationSequence.value.map((location) => ({
    rx: rx.value.map((r, i) => ({
      role: "R" + (i + 1),
      location_id: i ? r.location : location,
    })),
  }));
  const radio = refNeeded.value;
  const path = wireless.value ? "wireless" : "wired";
  return {
    name: title.value.trim() || undefined,
    job_id: props.job.job_id,
    job_version: props.job.version,
    stations,
    plan: {
      kind: "iq",
      source: props.job.scope.source,
      center_hz: center.value,
      capture: {
        mode: "snapshot",
        rounds: rounds.value,
        interval: minDelay.value ? "minimum" : "after_drain",
        interval_us: Math.round(minDelay.value * 1000),
      },
      rx: rx.value.map((r, i) => ({
        ...r,
        location: i ? r.location : stationSequence.value[0],
        role: "R" + (i + 1),
        movement: i ? "fixed" : "moving",
      })),
      sync: {
        method: radio
          ? "radio_ref"
          : sync.value === "none"
            ? "free"
            : "external",
        required: sync.value,
        leader: radio ? leader.value : undefined,
        ...(s31Callback.value && { tx_origin: "reference_callback" }),
      },
      silence: active
        ? undefined
        : radio || wireless.value
          ? "window"
          : silence.value,
      control_path: path,
      data_path: path,
      bridge: wireless.value ? bridge.value : undefined,
      tx_slots: slots.value.map((s, i) => ({
        ...s,
        id: "s" + (i + 1),
        frame: "test-he20",
      })),
    },
  };
});
watch(
  payload,
  () => {
    result.value = undefined;
    fault.value = "";
    published.value = "";
  },
  { flush: "sync" },
);
async function run(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  fault.value = "";
  try {
    await fn();
  } catch (e) {
    fault.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
async function refresh() {
  const [current, tasks] = await Promise.all([
    api<Job>(base),
    api(base + "/tasks"),
  ]);
  saved.value = tasks.items;
  emit("changed", current);
}
onMounted(() =>
  run(async () => {
    const [p, d, l, t] = await Promise.all([
      api("iq/profiles"),
      api("devices"),
      allPages<Site>(base + "/locations"),
      allPages<Site>(base + "/tx-sites"),
      refresh(),
    ]);
    profiles.value = p.items;
    devices.value = d.items;
    locations.value = l;
    sites.value = t;
    if (active) {
      addSlot();
      leader.value = slots.value[0].device;
    }
    addRx();
    ready.value = true;
  }),
);
function check() {
  if (timingError.value) return;
  run(async () => {
    result.value = undefined;
    published.value = "";
    result.value = await api("iq/plans/preview", payload.value);
  });
}
function publish() {
  run(async () => {
    const hash = result.value?.plan_hash;
    if (!hash || timingError.value) return;
    const savedPlan = await api("iq/plans/publish", {
      ...payload.value,
      plan_hash: hash,
    });
    result.value = undefined;
    await refresh();
    await nextTick();
    published.value = "已发布 " + savedPlan.stations + " 站的 IQ 计划。";
  });
}
const size = (n: number) => (n / 1048576).toFixed(2) + " MiB";
</script>
<template>
  <main class="planning">
    <div class="flow">
      <h1>IQ 采集计划</h1>
      <span class="stamp"
        >{{ active ? "定时发射与接收" : "频段监听" }} · {{ job.name }}</span
      >
      <a href="#observe/iq">回放 IQ8 文件</a>
      <a v-if="saved.length" :href="'#iq-queue/' + job.job_id">IQ 现场队列</a>
    </div>
    <section v-if="saved.length" class="paper stack">
      <h2>已发布 · {{ saved.length }}</h2>
      <details
        v-for="t in saved"
        :key="t.task_id"
        @toggle="opened.add(t.active_plan_version_id)"
      >
        <summary>
          {{ t.name }} · {{ t.radio.center_hz / 1e6 }} MHz ·
          {{ t.radio.rx.length }} 路接收 · {{ t.radio.capture.rounds }} 轮
        </summary>
        <IQSchedule
          v-if="active && opened.has(t.active_plan_version_id)"
          :key="t.active_plan_version_id"
          :plan="t.active_plan_version_id"
          :radio="t.radio"
          :leader-model="model(t.radio.sync.leader)"
          :profiles="profiles"
          :sites="sites"
          :label="label"
          :can-export="canExport"
          :expanded="bench?.plan === t.active_plan_version_id"
          @change="loadBench(t.active_plan_version_id, $event, t.radio)"
          v-slot="{ target }"
        >
          <section class="bench stack">
            <div class="flow">
              <button
                type="button"
                class="outline"
                :aria-expanded="bench?.plan === t.active_plan_version_id"
                @click="
                  bench?.plan === t.active_plan_version_id
                    ? (bench = undefined)
                    : loadBench(t.active_plan_version_id, target, t.radio)
                "
              >
                {{
                  bench?.plan === t.active_plan_version_id
                    ? "收起台架计划"
                    : "查看台架计划"
                }}
              </button>
              <small>仅供离线使用，不会发射或登记正式站次。</small>
            </div>
            <template v-if="bench && bench.plan === t.active_plan_version_id">
              <div class="flow">
                <button
                  type="button"
                  class="outline"
                  :disabled="!bench.file"
                  @click="downloadBench(t.active_plan_version_id, target)"
                >
                  <Download />导出台架计划
                </button>
              </div>
              <small v-if="bench.loading" role="status"
                >正在核对台架配置…</small
              >
              <p v-else-if="bench.reason" role="alert">{{ bench.reason }}</p>
              <small v-else-if="bench.file">
                {{ bench.file.station.tx_model || "S31" }} 发 ·
                <span
                  v-for="(receiver, index) in bench.file.station.rx"
                  :key="receiver.role"
                >
                  {{ receiver.role }}
                  {{ bench.file.station.rx_models?.[index] || "C5" }} 收（{{
                    receiver.code
                  }}） ·
                </span>
                每路 {{ bench.file.station.sample_count }} 对 · 时隙
                {{ bench.file.station.slots_us.join("、") }} μs ·
                {{
                  bench.file.station.tx_origin === "reference_callback"
                    ? "参考帧发送回调计时"
                    : "参考帧发送提交计时"
                }}
                · 接收提前 {{ bench.file.station.rx_lead_us }} μs
              </small>
            </template>
          </section>
        </IQSchedule>
        <template v-if="!active">
          <p v-for="r in t.radio.rx" :key="r.role">
            {{ r.role }} · {{ label(r.device) }} · {{ r.profile }}
          </p>
          <IQStation
            v-if="opened.has(t.active_plan_version_id)"
            :key="t.active_plan_version_id"
            :plan="t.active_plan_version_id"
            :radio="t.radio"
          />
        </template>
      </details>
    </section>
    <form v-if="ready" @submit.prevent="check">
      <fieldset :disabled="busy">
        <section class="paper stack">
          <h2 class="flow"><Radio />接收与采样</h2>
          <div v-if="active" class="flow preset">
            <button
              type="button"
              class="outline"
              :disabled="!preset"
              @click="applyPreset(preset)"
            >
              S31 发 · 双 C5 收
            </button>
            <button
              type="button"
              class="outline"
              :disabled="!mixedPreset"
              @click="applyPreset(mixedPreset)"
            >
              C5 发 · C5 和 S31 收
            </button>
            <small>{{
              !preset || !mixedPreset
                ? "台架预设需要 S31、两块 C5、两个 UE 点和一个 BS 点。"
                : "台架预设 · CH11 有线 · 每路 179456 对。仅填入参数，可继续修改。"
            }}</small>
          </div>
          <div v-else class="flow preset">
            <button
              type="button"
              class="outline"
              :disabled="!remotePreset"
              @click="useRemotePreset"
            >
              C5 无线监听 · 单轮
            </button>
            <small v-if="remotePreset">
              CH11 试验预设 · {{ remotePreset.receiver.label }} 接收，{{
                remotePreset.via.label
              }}
              桥接。仅填入参数，发布后需在本机核验。
            </small>
            <small v-else>无线试验需要两块 C5 和至少一个 UE 点。</small>
          </div>
          <div class="fields">
            <label
              >任务名称<input
                v-model="title"
                maxlength="100"
                :placeholder="active ? 'IQ 主动测量' : 'IQ 监听'"
            /></label>
            <label
              >中心频率<select v-model="center">
                <option v-for="f in centers" :key="f" :value="f">
                  {{ f / 1e6 }} MHz
                </option>
              </select></label
            >
            <label
              >每站轮数<input
                required
                type="number"
                min="1"
                max="10000"
                v-model.number="rounds"
            /></label>
            <label
              >最短轮间隔 (ms)<input
                required
                type="number"
                min="0"
                max="86400000"
                step="0.001"
                v-model.number="minDelay"
            /></label>
          </div>
          <small>每轮完整回读后再采。间隔填 0 表示不额外等待。</small>
          <div class="fields lined" v-for="(r, i) in rx" :key="i">
            <label
              >接收板 R{{ i + 1
              }}<select
                required
                v-model="r.device"
                @change="r.profile = limits(r.device)[0]?.id || ''"
              >
                <option
                  v-for="d in devices"
                  :key="d.device_id"
                  :value="d.device_id"
                >
                  {{ d.label }} · {{ d.model }}
                </option>
              </select></label
            >
            <label
              >接收点 R{{ i + 1
              }}<select v-if="!i && sweep" disabled>
                <option>
                  依次经过 {{ stationSequence.length }} 个点
                </option></select
              ><select v-else required v-model="r.location">
                <option
                  v-for="p in locations"
                  :key="p.location_id"
                  :value="p.location_id"
                >
                  {{ p.code }}
                </option>
              </select></label
            >
            <label
              >IQ8 采样档 R{{ i + 1
              }}<select required v-model="r.profile">
                <option v-for="p in limits(r.device)" :key="p.id" :value="p.id">
                  {{ (p.sample_count * 1000) / p.sample_rate_hz }} ms ·
                  {{ p.sample_rate_hz / 1e6 }} MSa/s
                </option>
              </select></label
            >
            <button
              v-if="i"
              type="button"
              class="outline"
              @click="rx.splice(i, 1)"
            >
              <X />移除 R{{ i + 1 }}
            </button>
          </div>
          <div class="flow">
            <button
              class="outline"
              type="button"
              @click="addRx"
              :disabled="
                rx.length >=
                Math.min(
                  locations.length,
                  devices.length -
                    (active ? new Set(slots.map((s) => s.device)).size : 0),
                )
              "
            >
              <Plus />增加接收板
            </button>
            <label class="inline"
              ><input type="checkbox" v-model="sweep" />R1
              按点位顺序移动，跳过固定接收点</label
            >
          </div>
        </section>
        <section class="paper stack">
          <h2 class="flow"><Clock3 />同步与控制</h2>
          <div class="fields">
            <label v-if="!active && !refNeeded && !wireless"
              >静默范围
              <select v-model="silence">
                <option value="window">采样窗口内静默</option>
                <option value="full_session">全程静默（需独立验证）</option>
              </select>
            </label>
            <label
              >同步要求<select v-model="sync">
                <template v-if="active"
                  ><option value="same_event">同一目标事件</option>
                  <option value="aligned">同事件并离线对齐</option></template
                >
                <template v-else
                  ><option value="none">独立监听</option>
                  <option value="same_event">外部事件后验确认</option>
                  <option value="trigger">窗外参考触发</option></template
                >
              </select></label
            >
            <label v-if="refNeeded"
              >参考板<select v-model="leader" required>
                <option
                  v-for="d in devices"
                  :key="d.device_id"
                  :value="d.device_id"
                >
                  {{ d.label }}
                </option>
              </select></label
            >
            <label
              >控制与回读<select v-model="wireless">
                <option :value="false">有线</option>
                <option :value="true">无线桥接</option>
              </select></label
            >
            <label v-if="wireless"
              >桥接板<select v-model="bridge" required>
                <option
                  v-for="d in devices"
                  :key="d.device_id"
                  :value="d.device_id"
                  :disabled="rx.some((r) => r.device === d.device_id)"
                >
                  {{ d.label }}
                </option>
              </select></label
            >
          </div>
          <div v-if="s31Timing" class="flow preset">
            <label
              >S31 发射计时
              <select v-model="s31Callback">
                <option :value="false">参考帧发送提交</option>
                <option :value="true">参考帧发送回调</option>
              </select>
            </label>
            <small>{{
              s31Callback
                ? "从参考帧发送成功的回调开始计时，抵消发送等待时间。双 C5 接收提前 100 μs。"
                : "默认从参考帧提交发送开始计时。双 C5 单轮台架接收提前 500 μs。"
            }}</small>
          </div>
          <small
            v-else-if="
              active &&
              model(leader) === 'C5' &&
              rx.length === 2 &&
              rx.some((r) => model(r.device) === 'S31') &&
              rx.some((r) => model(r.device) === 'C5')
            "
          >
            C5 发、C5 与 S31
            混合双收的单轮台架自动按参考帧发送回调计时，接收提前 100 μs。
          </small>
          <p v-if="!active && wireless" class="issue">
            无线监听试验仅支持 CH11、单块 C5 独立接收、另一块 C5
            桥接，每站单轮，最短轮间隔填
            0。窗外会发送管理帧，采样窗内静默尚未验证。
          </p>
          <p v-else-if="!active" :class="{ issue: refNeeded }">
            {{
              refNeeded
                ? "目标为采样窗内静默，窗外允许参考信号。"
                : silence === "full_session"
                  ? "全程静默 · 有线控制，无本系统射频发射计划。"
                  : "仅采样窗内静默，窗外可恢复板卡管理通信。"
            }}
          </p>
        </section>
        <section v-if="active" class="paper stack">
          <div class="flow">
            <h2 class="flow"><RadioTower />发射时隙</h2>
            <small>HE20 测试帧 · 各时间相对采样起点 · 单位 μs</small>
          </div>
          <div class="fields lined" v-for="(s, i) in slots" :key="i">
            <label
              >发射板 {{ i + 1
              }}<select v-model="s.device" required>
                <option
                  v-for="d in devices"
                  :key="d.device_id"
                  :value="d.device_id"
                >
                  {{ d.label }}
                </option>
              </select></label
            >
            <label
              >BS {{ i + 1
              }}<select v-model="s.bs" required>
                <option
                  v-for="p in sites"
                  :key="p.tx_site_id"
                  :value="p.tx_site_id"
                >
                  {{ p.code }}
                </option>
              </select></label
            >
            <label
              >开始<input
                type="number"
                min="0"
                required
                v-model.number="s.start_us"
            /></label>
            <label
              >预算<input
                type="number"
                min="1"
                required
                v-model.number="s.budget_us"
            /></label>
            <label
              >帧数<input
                type="number"
                min="1"
                max="100"
                required
                v-model.number="s.count"
            /></label>
            <label
              >帧间隔<input
                type="number"
                min="0"
                required
                v-model.number="s.spacing_us"
            /></label>
            <button
              type="button"
              class="outline"
              @click="slots.splice(i, 1)"
              :disabled="slots.length < 2"
            >
              <X />移除时隙
            </button>
          </div>
          <div>
            <button type="button" class="outline" @click="addSlot">
              <Plus />添加时隙
            </button>
          </div>
        </section>
        <div class="flow">
          <button type="submit" class="primary" :disabled="!!timingError">
            预览 IQ 计划</button
          ><small>仅离线规划，不切换固件，不发射。</small>
        </div>
      </fieldset>
    </form>
    <p role="alert" v-if="timingError">{{ timingError }}</p>
    <p role="alert" v-if="fault">{{ fault }}</p>
    <p role="status" v-if="published">{{ published }}</p>
    <section class="paper stack" v-if="result">
      <h2>预览 · {{ result.stations }} 站 × {{ result.rounds }} 轮</h2>
      <div class="flow">
        <span>共同采样窗 {{ result.common_window_us }} μs</span
        ><span>每轮 {{ size(result.bytes_per_round) }}</span
        ><strong>原始数据共 {{ size(result.total_bytes) }}</strong>
      </div>
      <template v-if="active">
        <small v-if="s31Callback"
          >S31 参考帧发送回调计时 · 双 C5 接收提前 100 μs</small
        >
        <div class="timeline" aria-label="采样时间轴">
          <span
            v-for="s in result.markers"
            :key="s.id"
            :style="{
              left: (100 * s.start_us) / result.common_window_us + '%',
              width: (100 * s.budget_us) / result.common_window_us + '%',
            }"
            >{{ s.id }}</span
          >
          <span
            class="tx"
            v-for="(s, i) in slots"
            :key="i"
            :style="{
              left: (100 * s.start_us) / result.common_window_us + '%',
              width: (100 * s.budget_us) / result.common_window_us + '%',
            }"
            >{{ i + 1 }}</span
          >
        </div>
        <small>A、V、B 为公共标记，数字表示发射时隙顺序。</small>
      </template>
      <p class="issue" v-for="msg in result.blockers" :key="msg">{{ msg }}</p>
      <div>
        <button
          :disabled="busy || !!timingError"
          class="primary"
          @click="publish"
        >
          发布 IQ 计划
        </button>
      </div>
    </section>
  </main>
</template>
<style scoped>
fieldset {
  display: grid;
  min-width: 0;
  padding: 0;
  margin: 0;
  border: 0;
  gap: 16px;
}
.fields {
  display: grid;
  gap: 12px;
  grid-template-columns: repeat(auto-fit, minmax(min(170px, 100%), 1fr));
  align-items: end;
}
.fields input,
.fields select {
  height: 42px;
}
.bench,
.preset {
  padding: 12px;
  background: var(--soft);
  border-radius: 8px;
  overflow-wrap: anywhere;
}
.bench small,
.preset small {
  flex: 1 1 14rem;
}
.bench {
  margin-block: 12px;
}
h2 svg {
  width: 19px;
  color: var(--accent);
}
.timeline {
  position: relative;
  height: 32px;
  background: var(--soft);
  border-radius: 6px;
}
.timeline span {
  position: absolute;
  background: var(--shade);
  color: var(--accent);
  height: 100%;
  text-align: center;
  line-height: 32px;
  overflow: hidden;
}
.timeline .tx {
  color: var(--on-action);
  background: var(--action);
}
[role="alert"] {
  color: var(--bad);
}
[role="status"] {
  color: var(--success);
}
@media (max-width: 600px) {
  .fields {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
  .paper {
    padding: 14px;
  }
}
</style>
