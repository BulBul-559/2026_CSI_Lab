<script setup lang="ts">
import { computed, onUnmounted, ref, shallowRef, watch } from "vue";
import { who } from "./api";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import IQStreamTimeline from "./IQStreamTimeline.vue";
import { type StreamNavigation } from "./iqStreamWindow";

type Kind = "report" | "packets" | "spool";
type Transport = {
  target_packets: number;
  submitted_packets: number | null;
  stored_packets: number;
  received_packets: number | null;
  enqueued_packets: number | null;
  processed_packets: number | null;
  queue_peak_packets: number | null;
  queue_capacity_packets: number | null;
  overflow_packets: number | null;
  terminal_status: string | null;
};
const packetCounters = [
  ["submitted_packets", "板端提交"],
  ["received_packets", "主机实收"],
  ["enqueued_packets", "主机入队"],
  ["processed_packets", "主机处理"],
  ["stored_packets", "已保存"],
  ["target_packets", "目标包数"],
  ["queue_peak_packets", "队列峰值"],
  ["queue_capacity_packets", "队列容量"],
  ["overflow_packets", "队列溢出"],
] as const;

function packetCount(count: number | null) {
  return count == null ? "未记录" : `${count.toLocaleString("zh-CN")} 包`;
}

type Summary = {
  kind: Kind;
  epoch: number;
  center_hz: number;
  rate_hz: number;
  recorded_pairs: number;
  start_known: boolean;
  end_known: boolean;
  complete: boolean;
  missing_pairs: number;
  gaps: number;
  gap_ranges?: [number, number][];
  duplicates: number;
  reordered: number;
  late?: number;
  other_epoch?: number;
  malformed?: number;
  longest_pairs: number;
  longest_start?: number | null;
  order?: "IQ" | "QI";
  navigation?: StreamNavigation;
  transport?: Transport;
  board_drops?: {
    capture_overruns: number;
    ring_drops: number;
    transport_drops: number;
  };
  failed?: boolean;
  simulated?: boolean;
  stop_confirmed?: boolean;
  preview?: IQResult;
};

const local = computed(
  () =>
    who.value?.local &&
    ["127.0.0.1", "localhost", "[::1]"].includes(location.hostname),
);
const kind = ref<Kind>("report"),
  order = ref(""),
  pending = ref(false),
  fault = ref("");
const input = ref<HTMLInputElement>(),
  source = shallowRef<File>(),
  result = shallowRef<Summary>();
const hints = {
  report:
    "选择 ESP-SDR 长流基准测试的统计 JSON（≤256 KiB）。仅核对计数、时长和缺口。",
  spool:
    "同时选中 status.json、index.jsonl 和 samples.iq8。状态 ≤256 KiB，索引 ≤8 MiB，原始流 ≤24 GB。",
  packets:
    "选择按接收顺序拼接的 ESR2 二进制文件（每包 1,376 字节，≤16 MiB，20 MSa/s）。按首包实例重排。",
};
let controller: AbortController | undefined;
function clear() {
  controller?.abort();
  controller = undefined;
  pending.value = false;
  source.value = undefined;
  result.value = undefined;
  fault.value = "";
}
watch([kind, order, local], clear);
onUnmounted(clear);

// An old Hub can omit navigation completely. Never combine a new, inconsistent
// index with the chart from another window or silently truncate its gap list.
function checkNavigation(summary: Summary, file?: File) {
  const nav = summary.navigation;
  if (summary.kind !== "spool" || nav === undefined) return;
  const invalid = () => {
    throw Error("连续段索引与文件不符，请重新核验。");
  };
  if (
    !nav ||
    !Array.isArray(nav.spans) ||
    !Number.isSafeInteger(nav.end_pair) ||
    nav.end_pair < 0 ||
    (summary.order !== "IQ" && summary.order !== "QI")
  )
    invalid();
  let position = 0,
    stored = 0,
    gaps = 0,
    longest = 0,
    first = null;
  for (const range of nav.spans) {
    if (!Array.isArray(range) || range.length !== 2) invalid();
    const [start, end] = range;
    if (
      !Number.isSafeInteger(start) ||
      !Number.isSafeInteger(end) ||
      start < position ||
      (stored && start === position) ||
      end <= start ||
      end > nav.end_pair
    )
      invalid();
    if (start > position) gaps++;
    if (end - start > longest) {
      longest = end - start;
      first = start;
    }
    stored += end - start;
    position = end;
  }
  if (position < nav.end_pair) gaps++;
  if (
    2 * stored !== file?.size ||
    stored !== summary.recorded_pairs ||
    nav.end_pair - stored !== summary.missing_pairs ||
    gaps !== summary.gaps ||
    longest !== summary.longest_pairs ||
    first !== (summary.longest_start ?? null) ||
    (summary.preview?.sample_count ?? 0) !== Math.min(longest, 179456) ||
    (summary.preview && summary.preview.order !== summary.order)
  )
    invalid();
}

async function load() {
  if (!local.value || pending.value || !who.value) return;
  clear();
  const files = Array.from(input.value?.files || []);
  const params = new URLSearchParams({ kind: kind.value });
  const request = new AbortController();
  controller = request;
  try {
    let blob: Blob, spool: File | undefined;
    if (kind.value === "spool") {
      const [status, index, raw] = [
        "status.json",
        "index.jsonl",
        "samples.iq8",
      ].map((name) => files.find((f) => f.name === name));
      if (files.length !== 3 || !status || !index || !raw)
        throw Error("请同时选择这三份文件。");
      if (
        status.size > 262144 ||
        index.size > 8388608 ||
        raw.size > 24000000000
      )
        throw Error("文件过大，请检查状态、索引与原始流大小。");
      params.set("status_bytes", String(status.size));
      params.set("index_bytes", String(index.size));
      spool = raw;
      blob = new Blob([status, index, raw]);
    } else {
      blob = files[0];
      if (!blob?.size) throw Error("请选择非空文件。");
      if (kind.value === "packets") {
        if (blob.size > 16777216 || blob.size % 1376 || !order.value)
          throw Error("请检查报文长度与分量顺序。");
        params.set("order", order.value);
      } else if (blob.size > 262144) throw Error("统计文件超过 256 KiB。");
    }
    const headers: Record<string, string> = {
      "content-type": "application/octet-stream",
      "X-Operator-ID": who.value.operator_id,
    };
    if (who.value.csrf_token) headers["X-CSRF-Token"] = who.value.csrf_token;
    pending.value = true;
    const response = await fetch("/api/v1/iq/esr2/replay?" + params, {
      method: "POST",
      body: blob,
      headers,
      signal: request.signal,
    });
    const summary = await response.json();
    request.signal.throwIfAborted();
    if (!response.ok) throw Error(summary.error?.message || "文件核验失败");
    checkNavigation(summary, spool);
    source.value = spool;
    result.value = summary;
  } catch (e) {
    if (controller !== request) return;
    fault.value = request.signal.aborted
      ? "已取消回读。"
      : (e as Error).message;
  } finally {
    if (controller === request) {
      pending.value = false;
      controller = undefined;
    }
  }
}
</script>
<template>
  <details class="paper" v-if="local">
    <summary>S31 长流实验 · 离线回读</summary>
    <form class="stack" @submit.prevent="load">
      <small
        >仅使用所选文件，在本机临时分析，不连接板卡，不写入正式档案。</small
      >
      <fieldset :disabled="pending" class="flow">
        <label
          >数据来源<select v-model="kind">
            <option value="report">历史统计报告</option>
            <option value="spool">长流数据与索引</option>
            <option value="packets">原始 ESR2 报文</option>
          </select></label
        >
        <label
          >实验文件<input
            :key="kind"
            ref="input"
            type="file"
            :multiple="kind === 'spool'"
            :accept="kind === 'report' ? '.json' : undefined"
            required
            @change="clear"
        /></label>
        <label v-if="kind === 'packets'"
          >分量顺序<select v-model="order" required>
            <option value="" disabled>请选择</option>
            <option value="IQ">I → Q</option>
            <option value="QI">Q → I</option>
          </select></label
        >
        <button type="submit" class="primary">
          {{ pending ? "正在核验…" : "核验文件" }}
        </button>
      </fieldset>
      <button v-if="pending" type="button" @click="controller?.abort()">
        取消回读
      </button>
      <small>{{ hints[kind] }}</small>
      <p role="alert" v-if="fault">{{ fault }}</p>
    </form>
    <section v-if="result" class="stack" aria-live="polite">
      <div class="flow">
        <b v-if="result.simulated">模拟故障注入</b>
        <b v-if="result.kind === 'report'">统计核对一致 · 无原始样本</b>
        <b v-if="result.kind === 'spool'">索引与原始流 SHA-256 已核对</b>
        <span
          >实例 {{ result.epoch }} · {{ result.rate_hz / 1e6 }} MSa/s ·
          {{ result.center_hz / 1e6 }} MHz{{
            result.kind === "packets" ? "（实验约定）" : ""
          }}</span
        >
      </div>
      <p :class="{ issue: !result.complete }">
        {{
          result.complete ? "文件内首尾及连续性核对一致" : "无法确认全程连续"
        }}
        <span v-if="result.failed"> · 接收异常中止</span>
        <span v-if="!result.start_known"> · 未从零点开始</span>
        <span v-if="!result.end_known"> · 末尾未知</span>
        <span v-if="result.stop_confirmed"> · 板端已确认停止</span>
        <span v-if="result.gaps"> · {{ result.gaps }} 处缺口</span>
      </p>
      <div class="flow">
        <span>已收 {{ result.recorded_pairs.toLocaleString() }} 点</span>
        <span>已知缺失 {{ result.missing_pairs.toLocaleString() }} 点</span>
        <span
          >最长连续
          {{ (result.longest_pairs / result.rate_hz).toFixed(7) }} 秒</span
        >
        <span
          >重复 {{ result.duplicates }} 包 · 乱序
          {{ result.reordered }} 包</span
        >
        <span v-if="result.kind !== 'report'"
          >迟到 {{ result.late }} · 跨实例 {{ result.other_epoch }} · 格式异常
          {{ result.malformed }}</span
        >
      </div>
      <small v-if="result.board_drops"
        >板端丢样（点） · 采集 {{ result.board_drops.capture_overruns }} ·
        环形缓冲 {{ result.board_drops.ring_drops }} · 传输
        {{ result.board_drops.transport_drops }}</small
      >
      <details v-if="result.transport" class="transport">
        <summary>回传计数</summary>
        <dl>
          <div v-for="[key, label] in packetCounters" :key="key">
            <dt>{{ label }}</dt>
            <dd>{{ packetCount(result.transport[key]) }}</dd>
          </div>
          <div>
            <dt>板端回执</dt>
            <dd>{{ result.transport.terminal_status ?? "未记录" }}</dd>
          </div>
        </dl>
        <small>
          板端提交按发送接口接受的包数统计。
          <template v-if="!result.end_known"
            >末尾未知，缺口仅统计已确认的区间。</template
          >
        </small>
      </details>
      <IQStreamTimeline
        v-if="
          result.kind === 'spool' && source && result.navigation && result.order
        "
        :raw="source"
        :navigation="result.navigation"
        :order="result.order"
        :initial="result.preview"
        :longest-start="result.longest_start"
        :end-known="result.end_known"
        :rate="result.rate_hz"
      />
      <template v-else>
        <details v-if="result.gap_ranges?.length">
          <summary>
            缺口位置（前 {{ result.gap_ranges.length }} 处，包含起点，不含终点）
          </summary>
          <div v-for="[start, end] in result.gap_ranges" :key="start">
            {{ start }} → {{ end }} · {{ end - start }} 点
          </div>
        </details>
        <template v-if="result.preview">
          <small
            >预览最长连续段 · 从样本 {{ result.longest_start }} 起的
            {{ result.preview.sample_count }} 点 ·
            {{ result.preview.order }} 顺序未经硬件核验</small
          >
          <IQPlots :data="result.preview" />
        </template>
      </template>
    </section>
  </details>
</template>
<style scoped>
form,
section {
  margin-top: 14px;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
fieldset {
  min-width: 0;
  border: none;
  padding: 0;
  margin: 0;
  align-items: end;
}
input,
select {
  height: 43px;
  max-width: 100%;
}
label {
  min-width: 0;
  max-width: 100%;
}
.transport {
  container-type: inline-size;
}
.transport summary {
  cursor: pointer;
  font-weight: 600;
  color: var(--accent);
  padding: 7px 0;
}
.transport dl {
  margin: 0 0 6px;
  display: grid;
  grid-template-columns: repeat(5, minmax(0, 1fr));
  gap: 12px;
  padding: 12px;
  border-radius: 8px;
  background: var(--soft);
}
.transport dt {
  color: var(--muted);
  font-size: 13px;
}
.transport dd {
  margin: 2px 0 0;
  font-weight: 600;
  font-variant-numeric: tabular-nums;
  overflow-wrap: anywhere;
}
@container (max-width: 640px) {
  .transport dl {
    grid-template-columns: repeat(2, minmax(0, 1fr));
  }
}
[role="alert"] {
  color: var(--bad);
}
</style>
