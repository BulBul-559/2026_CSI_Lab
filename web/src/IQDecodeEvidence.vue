<script setup lang="ts">
import { computed } from "vue";
import type { AnchorVerification } from "./iqAnchorDecode";
import IQAlignmentIssue from "./IQAlignmentIssue.vue";

const props = defineProps<{
  verification: AnchorVerification;
  disabled?: boolean;
}>();
const info = computed(() => props.verification.info);
const fit = computed(() => info.value?.alignment?.fit);
function number(value: number | undefined) {
  return value !== undefined && Number.isFinite(value)
    ? value.toLocaleString("zh-CN", { maximumFractionDigits: 3 })
    : "未测";
}
</script>

<template>
  <section v-if="info" class="decode" aria-label="独立解码">
    <template v-if="verification.verified">
      <strong class="verified">已独立核对同一目标帧</strong>
      <div class="details">
        <span v-if="info.targets?.length"
          >目标 {{ info.targets.join("、") }}</span
        >
        <span v-if="info.orders?.length === 2"
          >解码顺序 R1 {{ info.orders[0] }} · R2 {{ info.orders[1] }}</span
        >
        <span v-if="info.relative_fit_supported || !info.alignment?.error">{{
          info.relative_fit_supported ? "支持相对拟合" : "相对拟合未通过"
        }}</span>
      </div>
      <div class="details" v-if="fit">
        <span>R1 到 R2</span>
        <span>偏移 {{ number(fit.offset_samples) }} 点</span>
        <span>漂移 {{ number(fit.drift_ppm) }} ppm</span>
        <span
          >独立标记 V 残差
          {{ number(fit.validation_residual_samples) }} 点</span
        >
        <span v-if="info.alignment?.common_samples != null"
          >共同区间 {{ number(info.alignment.common_samples) }} 点</span
        >
      </div>
      <IQAlignmentIssue
        v-if="!info.relative_fit_supported && info.alignment?.error"
        :issue="info.alignment"
      />
      <small>相对拟合描述两路记录的时间关系，不能证明 ADC 同步采样。</small>
    </template>
    <strong v-else-if="verification.running" role="status"
      >正在独立解码两路已归档的 IQ 数据…</strong
    >
    <strong v-else-if="info.state === 'ready'">尚未独立解码</strong>
    <strong v-else-if="info.state === 'unavailable'">独立解码未启用</strong>
    <strong v-else class="failed">独立解码未通过</strong>
    <span v-if="info.error">{{ info.error }}</span>
    <span v-if="info.required === 'aligned'"
      >本计划要求样本对齐，目前不能通过审核。</span
    >
    <small v-if="!verification.verified"
      >尚未证明同帧。离线解码仅读取已保存的数据，不会重新发射。</small
    >
    <div v-if="verification.fault">
      <p role="alert">{{ verification.fault }}</p>
      <button
        type="button"
        class="outline"
        :disabled="disabled || verification.pending"
        @click="verification.refresh()"
      >
        刷新解码状态
      </button>
    </div>
    <div v-else-if="verification.canStart">
      <button
        type="button"
        class="outline"
        :disabled="disabled || verification.pending"
        @click="verification.start()"
      >
        {{
          verification.pending
            ? "正在提交…"
            : info.state === "failed"
              ? "重试离线解码"
              : "开始离线解码"
        }}
      </button>
    </div>
    <small
      v-else-if="
        !verification.local && ['ready', 'failed'].includes(info.state)
      "
      >仅 PC-A 本机管理入口可启动离线解码。</small
    >
  </section>
</template>

<style scoped>
.decode {
  display: grid;
  gap: 8px;
  padding: 12px;
  border: 1px solid var(--line);
  border-radius: 8px;
  background: var(--soft);
  overflow-wrap: anywhere;
}
.details {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 18px;
  font-variant-numeric: tabular-nums;
}
.verified {
  color: var(--accent);
}
.failed,
[role="alert"] {
  color: var(--bad);
}
</style>
