<script setup lang="ts">
import { computed, onMounted, ref, shallowRef } from "vue";
import { api, type Site } from "./api";
import IQStation from "./IQStation.vue";

export type IQRadio = {
  source: "listen" | "scheduled";
  center_hz: number;
  frequencies_hz?: number[];
  silence: "window" | "full_session" | null;
  capture: {
    mode: "snapshot";
    rounds: number;
    interval: "after_drain" | "minimum" | "strict";
    interval_us: number;
  };
  sync: {
    method: "free" | "radio_ref" | "external";
    leader: string | null;
    tx_origin?: "reference_callback";
    required: "none" | "trigger" | "same_event" | "aligned";
  };
  control_path: "wired" | "wireless";
  data_path: "wired" | "wireless";
  bridge: string | null;
  rx: {
    role: string;
    device: string;
    profile: string;
    movement: "fixed" | "moving";
  }[];
  tx_slots: {
    id: string;
    device: string;
    bs: string;
    start_us: number;
    budget_us: number;
    count: number;
    spacing_us: number;
    jitter_us: number;
    frame: string;
  }[];
};
type Station = {
  ordinal: number;
  plan_version_id: string;
  station_id: string;
  required: boolean;
  skip_reason: string | null;
  instruction: string;
  rx: {
    role: string;
    device_id: string;
    device_name: string;
    code: string;
    xyz_m: number[];
  }[];
};
export type ScheduleTarget = {
  ordinal: number;
  station_id: string;
  plan_hash: string;
  count: number;
  skipped: boolean;
};
export type Schedule = {
  plan_hash: string;
  items: Station[];
  available: boolean;
  reason?: string;
  readout?: string | null;
  tx_device_id?: string;
  tx_device_name?: string;
  tx_site_code?: string;
  slots_us?: number[];
};
const props = defineProps<{
  plan: string;
  radio: IQRadio;
  leaderModel?: string;
  profiles: { id: string; sample_count: number; sample_rate_hz: number }[];
  label: (id: string) => string;
  sites: Site[];
  expanded: boolean;
  canExport: boolean;
}>();
const emit = defineEmits<{ change: [target: ScheduleTarget] }>();
const schedule = shallowRef<Schedule>();
const locked = ref(false);
const fault = ref("");
const profiles = computed(() =>
  props.radio.rx.map((r) => props.profiles.find((p) => p.id === r.profile)),
);
const bytes = computed(() =>
  profiles.value.reduce((sum, p) => sum + 2 * (p?.sample_count ?? 0), 0),
);
const size = (n: number) => (n / 1048576).toFixed(2) + " MiB";
const rounds = computed(() => props.radio.capture.rounds);
// Keep just a cursor. Expanding every station by every round may allocate millions of rows.
const cursor = ref(0);
const total = computed(
  () => (schedule.value?.items.length ?? 0) * rounds.value,
);
const round = computed(() => (cursor.value % rounds.value) + 1);
const station = computed(
  () => schedule.value?.items[Math.floor(cursor.value / rounds.value)],
);
const target = computed<ScheduleTarget | undefined>(() =>
  station.value && schedule.value
    ? {
        ordinal: station.value.ordinal,
        station_id: station.value.station_id,
        plan_hash: schedule.value.plan_hash,
        count: schedule.value.items.length,
        skipped: !!station.value.skip_reason,
      }
    : undefined,
);
const receivers = computed(() =>
  props.radio.rx.map((r, i) => ({
    ...r,
    point: station.value?.rx.find((p) => p.role === r.role),
    metrics: profiles.value[i],
  })),
);
function jump(index: number) {
  if (
    locked.value ||
    !Number.isInteger(index) ||
    index < 0 ||
    index >= total.value
  )
    return;
  const old = station.value?.ordinal;
  cursor.value = index;
  if (props.expanded && target.value && old !== target.value.ordinal)
    emit("change", target.value);
}
function changeRound(event: Event) {
  const el = event.target as HTMLInputElement;
  const n = el.valueAsNumber;
  if (Number.isInteger(n) && n >= 1 && n <= rounds.value)
    jump(cursor.value - round.value + n);
  el.value = String(round.value);
}
onMounted(async () => {
  try {
    const result = await api<Schedule>(
      "iq/plans/" + encodeURIComponent(props.plan) + "/stations",
    );
    if (
      !/^[a-f0-9]{64}$/.test(result.plan_hash) ||
      !result.items.length ||
      result.items.some(
        (s, i) =>
          s.plan_version_id !== props.plan ||
          !s.station_id ||
          s.ordinal !== i + 1 ||
          s.rx.length !== props.radio.rx.length ||
          props.radio.rx.some(
            (r) =>
              !s.rx.some((p) => r.role === p.role && r.device === p.device_id),
          ),
      )
    ) {
      throw new Error("站次与已发布的计划不符，请刷新后重新核对。");
    }
    schedule.value = result;
  } catch (error) {
    fault.value = (error as Error).message;
  }
});
</script>
<template>
  <section class="station stack" aria-label="主动 IQ 排程">
    <p v-if="fault" role="alert">{{ fault }}</p>
    <small v-else-if="!schedule" role="status">正在读取已发布的站次…</small>
    <template v-else-if="station && target">
      <div class="flow">
        <strong
          >{{
            schedule.readout === "anchor" && schedule.available
              ? "双收试验"
              : "只读排程"
          }}
          · {{ schedule.items.length }} 站 × {{ rounds }} 轮</strong
        >
        <span class="stamp">浏览位置 {{ cursor + 1 }} / {{ total }}</span>
      </div>
      <small
        >浏览排程不会发射或更新采集进度。<template
          v-if="schedule.readout !== 'anchor'"
          >当前 Hub 未开放主动发射。</template
        ></small
      >
      <div class="flow">
        <label class="inline"
          >{{ expanded ? "台架站次" : "IQ 站次" }}
          <select
            :value="station.ordinal"
            :disabled="locked"
            @change="
              jump(
                (Number(($event.target as HTMLSelectElement).value) - 1) *
                  rounds,
              )
            "
          >
            <option
              v-for="s in schedule.items"
              :value="s.ordinal"
              :key="s.ordinal"
            >
              第 {{ s.ordinal }} 站{{
                s.skip_reason ? " · 已跳过" : s.required ? "" : " · 可选"
              }}
            </option>
          </select>
        </label>
        <div v-if="rounds > 1" class="flow step">
          <button
            type="button"
            class="outline"
            :disabled="cursor === 0"
            @click="jump(cursor - 1)"
          >
            上一轮
          </button>
          <label class="inline"
            >第<input
              type="number"
              aria-label="站内轮次"
              inputmode="numeric"
              min="1"
              :max="rounds"
              :value="round"
              @change="changeRound"
            />轮</label
          >
          <button
            type="button"
            class="outline"
            :disabled="cursor === total - 1"
            @click="jump(cursor + 1)"
          >
            下一轮
          </button>
        </div>
      </div>
      <p v-if="station.skip_reason">本站已跳过 · {{ station.skip_reason }}</p>
      <p v-if="station.instruction">{{ station.instruction }}</p>
      <div class="sequence">
        <div>
          <strong v-if="radio.sync.leader"
            >参考板 · {{ label(radio.sync.leader) }}</strong
          >
          <small v-if="radio.sync.tx_origin === 'reference_callback'">
            S31 参考帧发送回调计时 · 接收提前 100 μs
          </small>
          <small
            v-else-if="
              leaderModel === 'S31' &&
              schedule.readout === 'anchor' &&
              !('tx_origin' in radio.sync)
            "
          >
            S31 参考帧发送提交计时 · 接收提前 500 μs
          </small>
          <small
            >{{ radio.center_hz / 1e6 }} MHz ·
            {{
              radio.sync.required === "aligned"
                ? "要求样本对齐"
                : "要求同一事件"
            }}</small
          >
          <small
            >{{ radio.control_path === "wired" ? "有线" : "无线" }}控制 ·
            {{ radio.data_path === "wired" ? "有线" : "无线" }}回读<span
              v-if="radio.bridge"
            >
              · 桥接 {{ label(radio.bridge) }}</span
            ></small
          >
        </div>
        <div v-for="r in receivers" :key="r.role">
          <strong
            >{{ r.role }} · {{ r.point?.device_name }} · {{ r.point?.code }}（{{
              r.movement === "moving" ? "移动" : "固定"
            }}）</strong
          >
          <small>UE · {{ r.point?.xyz_m.join(" / ") }} m</small>
          <small>{{ r.profile }}</small>
          <small v-if="r.metrics"
            >{{ r.metrics.sample_rate_hz / 1e6 }} MS/s ·
            {{ r.metrics.sample_count }} 对 ·
            {{
              +(
                (r.metrics.sample_count * 1000) /
                r.metrics.sample_rate_hz
              ).toFixed(5)
            }}
            ms</small
          >
          <small v-else>找不到该档位，无法估算数据量。</small>
        </div>
      </div>
      <div class="slots">
        <strong>业务时隙 · 相对计划采样起点</strong>
        <div v-for="(s, i) in radio.tx_slots" :key="s.id">
          <span
            >{{ i + 1 }} · {{ s.start_us }}–{{
              s.start_us + s.budget_us
            }}
            μs<span v-if="s.jitter_us"> ±{{ s.jitter_us }} μs</span></span
          >
          <span
            >{{ label(s.device) }} · BS
            {{ sites.find((p) => p.tx_site_id === s.bs)?.code || s.bs }} ·
            {{ s.frame }} × {{ s.count }} 帧<span v-if="s.count > 1">
              · 间隔 {{ s.spacing_us }} μs</span
            ></span
          >
        </div>
      </div>
      <small v-if="profiles.every(Boolean)"
        >原始 IQ8 预算 · 每轮 {{ size(bytes) }} · 每站
        {{ size(bytes * rounds) }} · 全计划 {{ size(bytes * total) }}</small
      >
      <small v-if="rounds > 1"
        >每轮回读完成后重新同步，轮间有空档。{{
          radio.capture.interval === "minimum"
            ? "相邻轮起点至少间隔 " + radio.capture.interval_us / 1000 + " ms。"
            : "回读后不额外等待。"
        }}台架导出仅支持单轮计划。</small
      >
      <small v-if="!canExport" role="note"
        >仅 PC-A 本机管理入口可核验设备、发射或导出兼容的单轮台架计划。</small
      >
      <slot v-else-if="rounds === 1 && !target.skipped" :target="target" />
      <IQStation
        v-if="schedule.readout === 'anchor' && rounds === 1 && !target.skipped"
        :key="station.station_id"
        :plan="plan"
        :radio="radio"
        :anchor="{
          schedule,
          leaderModel,
          station: station.station_id,
          site: sites.find((p) => p.tx_site_id === radio.tx_slots[0]?.bs)?.code,
        }"
        @locked="locked = $event"
      />
      <small v-else-if="schedule.reason">{{ schedule.reason }}</small>
    </template>
  </section>
</template>
<style scoped>
.station {
  margin-top: 12px;
  gap: 12px;
  overflow-wrap: anywhere;
}
.sequence {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(190px, 100%), 1fr));
  gap: 8px;
}
.sequence > div,
.slots {
  display: grid;
  align-content: start;
  gap: 6px;
  background: var(--soft);
  border-radius: 8px;
  padding: 12px;
}
.slots > div {
  display: flex;
  gap: 4px 16px;
  flex-wrap: wrap;
}
.slots > div > span:first-child {
  font-variant-numeric: tabular-nums;
  min-width: min(11rem, 100%);
  color: var(--accent);
}
.step {
  gap: 6px;
}
.inline {
  white-space: nowrap;
}
.inline select {
  width: auto;
}
.step input {
  width: 5.3rem;
  padding-inline: 5px;
}
.step button {
  padding-inline: 8px;
}
[role="alert"] {
  color: var(--bad);
}
</style>
