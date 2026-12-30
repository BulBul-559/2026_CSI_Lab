<script lang="ts">
export type AnchorLane = {
  role: string;
  model: string;
  device_id: string;
  item_id: string;
  order: "QI";
};
export type AnchorRecovery = {
  anchor?: {
    trigger_verified?: boolean;
    storage_confirmed?: boolean;
    restored?: boolean;
  };
};
export type AnchorTransmission = {
  queued: number;
  acked: number;
  planned: number;
  fault: string;
};
export type AnchorSegment = {
  lane?: number;
  round_no: number;
  error?: string | null;
  metadata?: {
    item_id?: string;
    role?: string;
    board?: string;
    sha256?: string;
    byte_count?: number;
  };
};
</script>

<script setup lang="ts">
import { computed, ref, shallowRef, watch } from "vue";
import { api } from "./api";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import IQDecodeEvidence from "./IQDecodeEvidence.vue";
import type { AnchorVerification } from "./iqAnchorDecode";

type Preview = IQResult & {
  same_event_verified?: boolean;
  events?: {
    id: string;
    role: "target" | "marker";
    slot_id: number;
    first: number;
    end: number;
  }[];
};

const props = defineProps<{
  runId: string;
  state: string;
  lanes?: AnchorLane[];
  segments?: AnchorSegment[];
  recovery?: AnchorRecovery;
  transmission?: AnchorTransmission;
  verification: AnchorVerification;
  disabled?: boolean;
}>();
const faults: Record<string, string> = {
  TIMEOUT: "发射超时",
  STOP: "发射已停止",
  EXPIRED: "发射授权已过期",
  LATE: "错过发射时隙",
  SEND: "提交发射失败",
  NACK: "发射回调报告失败",
  LATE_ACK: "发射回调超出时限",
  HOME: "发射板恢复未确认",
};
// Never infer transmitter activity from the count of received IQ segments.
const tx = computed(() => {
  const t = props.transmission;
  if (
    !t ||
    ![5, 6].includes(t.planned) ||
    !Number.isSafeInteger(t.queued) ||
    !Number.isSafeInteger(t.acked) ||
    t.acked < 0 ||
    t.acked > t.queued ||
    t.queued > t.planned
  )
    return;
  return t;
});
// Both segments are round 1. Only the explicit lane joins a segment to
// its receiver. Never infer that association from the SQL return order.
const channels = computed(() => {
  const { lanes, segments } = props;
  if (lanes?.length !== 2 || !segments) return [];
  return lanes.map((entry, i) => {
    const number = i + 1;
    const found = segments.filter((s) => s.lane === number && s.round_no === 1);
    const part = found.length === 1 ? found[0] : undefined;
    const metadata = part?.metadata;
    const fault = !part
      ? found.length
        ? "同一路存在多段"
        : "未收到数据段"
      : part.error ||
        (!entry.item_id ||
        entry.item_id !== metadata?.item_id ||
        entry.role !== metadata?.role ||
        entry.model !== metadata?.board
          ? "数据段与接收板信息不符"
          : "");
    return { number, label: entry.role + " · " + entry.model, metadata, fault };
  });
});
const valid = computed(() => channels.value.filter((c) => !c.fault));
const lane = ref(1),
  chart = shallowRef<Preview>(),
  error = ref("");
const selected = computed(() =>
  valid.value.find((c) => c.number === lane.value),
);
const events = computed(() => {
  const data = chart.value;
  if (
    !props.verification.verified ||
    !data?.same_event_verified ||
    !(data.rate_hz > 0)
  )
    return [];
  return (
    data.events?.filter(
      (e) =>
        Number.isSafeInteger(e.first) &&
        Number.isSafeInteger(e.end) &&
        e.first >= 0 &&
        e.first < e.end &&
        e.end <= data.sample_count,
    ) ?? []
  );
});
watch(
  valid,
  () => {
    if (!selected.value) lane.value = valid.value[0]?.number ?? 1;
  },
  { immediate: true },
);
watch(
  [
    () => selected.value?.number,
    () => selected.value?.metadata?.sha256,
    () => props.runId,
    () => props.verification.verified,
  ],
  async ([, , id, verified], _, cleanup) => {
    const channel = selected.value;
    chart.value = undefined;
    error.value = "";
    if (!channel) return;
    const controller = new AbortController();
    cleanup(() => controller.abort());
    try {
      const data = await api<Preview>(
        "iq/runs/" +
          encodeURIComponent(id) +
          "/preview?round_no=1&lane=" +
          channel.number,
        undefined,
        "GET",
        undefined,
        controller.signal,
      );
      if (controller.signal.aborted) return;
      const order = props.verification.info?.orders?.[channel.number - 1];
      if (
        !data.verified ||
        (verified &&
          (data.same_event_verified !== true ||
            (!!order && data.order !== order))) ||
        !channel.metadata?.sha256 ||
        data.sha256 !== channel.metadata.sha256
      )
        throw Error("回放与所选接收段不符，请刷新记录。");
      chart.value = data;
    } catch (e) {
      if (!controller.signal.aborted) error.value = (e as Error).message;
    }
  },
  { immediate: true },
);
</script>

<template>
  <section class="stack" aria-label="主动双收记录">
    <section v-if="tx" class="tx" aria-label="发射结果">
      <strong>{{ faults[tx.fault] || "发射异常" }} · {{ tx.fault }}</strong>
      <span
        >计划 {{ tx.planned }} 帧（参考 1、标记 3、业务
        {{ tx.planned - 4 }}）</span
      >
      <div>
        <span>已提交 {{ tx.queued }} 帧</span>
        <span>成功回调 {{ tx.acked }} 次</span>
        <span>未提交 {{ tx.planned - tx.queued }} 帧</span>
      </div>
      <small>发射端回调不能证明两路收到了同一帧。</small>
    </section>
    <IQDecodeEvidence :verification="verification" :disabled="disabled" />
    <p class="notice">
      双收试验 ·
      <template v-if="!verification.info"
        >尚未离线解码，同帧和样本对齐均未验证。</template
      >各路按自身采样起点回放，分量顺序未标定。<template
        v-if="!verification.info && state === 'pending_review'"
        >可保留待复核或拒收，暂不能通过审核。</template
      >
    </p>
    <small>
      {{
        recovery?.anchor?.trigger_verified === true
          ? "触发回执已核对"
          : "触发待核对"
      }}
      ·
      {{
        recovery?.anchor?.storage_confirmed === true
          ? "存储已确认"
          : "存储待核对"
      }}
      ·
      {{
        recovery?.anchor?.restored === true
          ? "板卡已恢复"
          : "请核对板卡恢复状态"
      }}
    </small>
    <p v-if="!channels.length" role="alert">
      缺少双路接收信息，无法对应数据段。
    </p>
    <p v-for="channel in channels" :key="channel.number">
      <strong>{{ channel.label }}</strong>
      <span v-if="channel.metadata?.byte_count !== undefined">
        · 已归档
        {{ channel.metadata.byte_count.toLocaleString("zh-CN") }} 字节</span
      >
      <span v-if="channel.fault" class="issue">
        · {{ channel.fault }}，此路不可回放</span
      >
    </p>
    <div class="flow">
      <label v-if="valid.length"
        >接收路回放
        <select v-model.number="lane">
          <option
            v-for="channel in valid"
            :key="channel.number"
            :value="channel.number"
          >
            {{ channel.label }}
          </option>
        </select>
      </label>
      <a
        v-if="
          valid.length === 2 && ['pending_review', 'rejected'].includes(state)
        "
        :href="'/api/v1/iq/runs/' + runId + '/export?research=true'"
        >研究导出 · 双路 IQ H5</a
      >
      <a
        v-if="
          valid.length === 2 &&
          state === 'accepted' &&
          verification.verified &&
          verification.info?.required === 'same_event'
        "
        :href="'/api/v1/iq/runs/' + runId + '/export'"
        >导出已通过的双路 IQ H5</a
      >
    </div>
    <p v-if="error" role="alert">{{ error }}</p>
    <p v-else-if="selected && !chart" role="status">
      正在读取 {{ selected.label }}…
    </p>
    <template v-if="chart">
      <small
        >{{ selected?.label }} ·
        {{ chart.sample_count.toLocaleString("zh-CN") }} 对 ·
        {{ chart.duration_ms.toFixed(4) }} ms · {{ chart.order }} · CRC32
        {{ chart.crc32 }}
      </small>
      <small
        >均方根 {{ chart.quality.rms_dbfs.toFixed(2) }} dBFS · 削顶比例
        {{ (chart.quality.clip_ratio * 100).toFixed(3) }}%</small
      >
      <section v-if="events.length" class="decoded" aria-label="已解码帧">
        <strong>已解码帧 · 相对本路采样起点</strong>
        <div v-for="e in events" :key="e.id">
          <span>{{ e.id }} · {{ e.role === "target" ? "目标" : "标记" }}</span>
          <span
            >起点 {{ ((e.first * 1e6) / chart.rate_hz).toFixed(2) }} µs</span
          >
          <span
            >持续
            {{ (((e.end - e.first) * 1e6) / chart.rate_hz).toFixed(2) }}
            µs</span
          >
        </div>
      </section>
      <p
        class="issue"
        v-for="message in chart.quality.warnings.filter(
          (w) => !w.startsWith('双收试验仅供研究'),
        )"
        :key="message"
      >
        {{ message }}
      </p>
      <IQPlots :data="chart" />
    </template>
  </section>
</template>

<style scoped>
.tx {
  display: grid;
  gap: 6px;
  padding: 12px;
  background: var(--bad-bg);
  color: var(--ink);
  border-inline-start: 3px solid var(--bad);
  border-radius: 8px;
  overflow-wrap: anywhere;
}
.tx strong {
  color: var(--bad);
}
.decoded {
  display: grid;
  gap: 4px;
  font-size: 0.92rem;
}
.tx div,
.decoded div {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  font-variant-numeric: tabular-nums;
}
</style>
