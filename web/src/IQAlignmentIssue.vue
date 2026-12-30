<script setup lang="ts">
export type AlignmentIssue = {
  error?: string;
  failed_marker?: "A" | "B" | "V";
  confidence?: number;
  threshold?: number;
};
defineProps<{ issue: AlignmentIssue }>();
const explanations = new Map([
  ["MARKER_UNCONFIRMED", "两路没有同时确认 A、B、V 三个标记帧。"],
  ["MARKERS_NOT_DISTINCT", "不同标记帧的局部波形过于相似，无法可靠区分。"],
  ["MARKER_AMBIGUOUS_OR_WEAK", "标记帧的相关峰不唯一或强度不足。"],
  ["DRIFT_OR_V_RESIDUAL", "时钟漂移或独立标记 V 的残差超限。"],
  ["TARGET_TIME_MISMATCH", "两路目标帧时间与拟合结果不符。"],
]);
const score = (value?: number) =>
  typeof value === "number" && value >= 0 && value <= 1
    ? value.toLocaleString("zh-CN", {
        minimumFractionDigits: 2,
        maximumFractionDigits: 6,
      })
    : "";
</script>

<template>
  <section v-if="issue.error" class="diagnostic" aria-label="相对拟合诊断">
    <strong>相对拟合未通过</strong>
    <span>{{ explanations.get(issue.error) || issue.error }}</span>
    <template v-if="issue.failed_marker">
      <div class="metrics">
        <span>标记 {{ issue.failed_marker }}</span>
        <span v-if="score(issue.confidence)"
          >局部相关峰值 {{ score(issue.confidence) }}</span
        >
        <span v-if="score(issue.threshold)"
          >阈值 {{ score(issue.threshold) }}</span
        >
      </div>
      <small
        >仅用于判断该标记的局部匹配。峰值还需唯一，不能代表整段信号质量或证明硬件同步。</small
      >
    </template>
  </section>
</template>

<style scoped>
.diagnostic {
  display: grid;
  gap: 6px;
  overflow-wrap: anywhere;
}
.metrics {
  display: flex;
  flex-wrap: wrap;
  gap: 4px 16px;
  font-variant-numeric: tabular-nums;
}
</style>
