<script setup lang="ts">
import { ref, shallowRef, watch } from "vue";
import { Download, ChartNoAxesCombined } from "lucide-vue-next";
import IQPlots, { type IQResult } from "./IQPlots.vue";
import IQObserve from "./IQObserve.vue";
import IQH5Replay from "./IQH5Replay.vue";
import IQStreamReplay from "./IQStreamReplay.vue";

const file = shallowRef<File>(),
  data = shallowRef<IQResult>();
const rate = ref(20),
  center = ref(2462),
  order = ref(""),
  checksum = ref("");
const pending = ref(false),
  fault = ref("");
watch([file, rate, center, order, checksum], () => {
  data.value = undefined;
  fault.value = "";
});
async function load(exportH5 = false) {
  const raw = file.value;
  if (!raw || pending.value) return;
  fault.value = "";
  if (raw.size < 2 || raw.size % 2 || raw.size > 16515072) {
    fault.value = "请选择长度为偶数的 IQ8 原始段，最多 16,515,072 字节。";
    return;
  }
  const params = new URLSearchParams({
    order: order.value,
    rate_hz: String(Math.round(rate.value * 1e6)),
    center_hz: String(Math.round(center.value * 1e6)),
  });
  if (checksum.value || data.value?.crc32)
    params.set("checksum", checksum.value || data.value!.crc32);
  if (exportH5) params.set("export", "true");
  pending.value = true;
  try {
    const res = await fetch("/api/v1/iq/preview?" + params, {
      method: "POST",
      headers: { "Content-Type": "application/octet-stream" },
      body: raw,
    });
    if (!res.ok) throw Error((await res.json()).error?.message || "读取失败");
    if (!exportH5) {
      data.value = await res.json();
      return;
    }
    const url = URL.createObjectURL(await res.blob());
    const a = document.createElement("a");
    a.href = url;
    a.download = "iq-" + data.value!.crc32 + ".h5";
    a.click();
    window.setTimeout(() => URL.revokeObjectURL(url), 30000);
  } catch (e) {
    fault.value = (e as Error).message;
  } finally {
    pending.value = false;
  }
}
</script>
<template>
  <main class="planning">
    <div class="flow">
      <h1>IQ 观测与回放</h1>
      <div class="switch" aria-label="信号类型">
        <a href="#observe">CSI</a
        ><button class="on" aria-pressed="true">IQ 回放</button>
      </div>
    </div>
    <IQObserve />
    <IQH5Replay />
    <IQStreamReplay />
    <form class="paper stack" @submit.prevent="load()">
      <div class="flow">
        <h2>打开原始段</h2>
        <small
          >有符号 8 位交错数据 · 文件交由当前 Hub
          临时分析，不写入采集档案</small
        >
      </div>
      <fieldset :disabled="pending">
        <label
          >IQ8 文件<input
            required
            type="file"
            accept=".bin,.iq8,.raw"
            @change="file = ($event.target as HTMLInputElement).files?.[0]"
        /></label>
        <label
          >分量顺序<select required v-model="order">
            <option disabled value="">请选择</option>
            <option value="IQ">I → Q</option>
            <option value="QI">Q → I</option>
          </select></label
        >
        <label
          >中心频率 (MHz)<input
            type="number"
            required
            min="0.000001"
            max="10000"
            step="0.000001"
            v-model.number="center"
        /></label>
        <label
          >采样率 (MSa/s)<input
            type="number"
            required
            min="0.000001"
            max="100"
            step="0.000001"
            v-model.number="rate"
        /></label>
        <label
          >期望 CRC32<input
            v-model.trim="checksum"
            placeholder="可选 · 8 位十六进制"
            pattern="[A-Fa-f0-9]{8}"
            maxlength="8"
        /></label>
      </fieldset>
      <div class="flow">
        <button class="primary" :disabled="!file || !order || pending">
          <ChartNoAxesCombined />{{ pending ? "处理中…" : "分析波形" }}
        </button>
        <small
          >请按原采样设置填写。交换 I/Q
          会翻转频谱，文件本身无法确认分量顺序。</small
        >
      </div>
      <p role="alert" v-if="fault">{{ fault }}</p>
    </form>
    <template v-if="data">
      <section class="paper stack">
        <div class="flow">
          <h2>
            {{ data.sample_count.toLocaleString("en-US") }} 个复采样点 ·
            {{ data.duration_ms.toFixed(4) }} ms
          </h2>
          <span class="stamp"
            >CRC32 {{ data.crc32 }} ·
            {{ data.verified ? "已核对" : "仅计算" }}</span
          >
          <button class="outline" :disabled="pending" @click="load(true)">
            <Download />导出 IQ H5
          </button>
        </div>
        <div class="flow">
          <span
            >有效值
            <strong>{{ data.quality.rms_dbfs.toFixed(2) }} dBFS</strong></span
          >
          <span
            >削顶
            <strong
              >{{ (data.quality.clip_ratio * 100).toFixed(3) }}%</strong
            ></span
          >
          <span
            >直流 I / Q
            <strong
              >{{ data.quality.dc_i.toFixed(2) }} /
              {{ data.quality.dc_q.toFixed(2) }}</strong
            ></span
          >
          <span
            >能量差
            <strong>{{ data.quality.imbalance_db.toFixed(2) }} dB</strong></span
          >
        </div>
        <p v-if="data.quality.warnings.length" class="issue">
          {{ data.quality.warnings.join(" · ") }}
        </p>
        <details>
          <summary>原始段指纹</summary>
          <code>SHA-256 {{ data.sha256 }}</code>
        </details>
      </section>
      <IQPlots :data="data" />
    </template>
  </main>
</template>
<style scoped>
fieldset {
  padding: 0;
  margin: 0;
  border: none;
  min-width: 0;
  display: grid;
  grid-template-columns: 2fr repeat(4, minmax(110px, 1fr));
  align-items: end;
  gap: 14px;
}
input,
select {
  height: 43px;
}
.switch a {
  padding: 5px 15px;
}
[role="alert"] {
  color: var(--bad);
}
@media (max-width: 940px) {
  fieldset {
    grid-template-columns: 1fr 1fr;
  }
  label:first-child {
    grid-column: 1/-1;
  }
  .paper {
    padding: 14px;
  }
}
</style>
