<script setup lang="ts">
import { labels, type Stability } from "./stability";

defineProps<{ result: Stability }>();
const unit = (value: number | null, suffix = " dB") =>
  value == null ? "—" : value.toFixed(2) + suffix;
</script>
<template>
  <section class="metrics" aria-label="采集数据健康检查">
    <div class="assessment" :class="result.status">
      <b>{{ labels[result.status] }}</b>
      <span v-if="result.reasons.length">{{ result.reasons[0] }}</span>
      <span v-if="result.checks.length">
        异常 {{ result.bad_cells }} 格（含相位异常 {{ result.phase_cells }} 格）
        · 影响 {{ result.bad_packets }} / {{ result.count }} 包
      </span>
    </div>
    <ul v-if="result.checks.length">
      <li v-for="check in result.checks" :key="check.label">
        <span>{{ check.label }}</span><span>{{ check.value }}</span
        ><b :class="check.status">{{ labels[check.status] }}</b>
      </li>
    </ul>
    <div v-if="result.examples.length || result.worst" class="locate">
      <span v-if="result.examples.length"
        >关注包示例 #{{ result.examples.join("、#") }}</span
      >
      <span v-if="result.worst">
        最突出异常 · 第 {{ result.worst.packet }} 包 · 发射序号 #{{
          result.worst.seq
        }}
        · k = {{ result.worst.k }}<br />幅度偏差
        {{ result.worst.delta_db > 0 ? "+" : ""
        }}{{ unit(result.worst.delta_db) }} · 相位残差
        {{ unit(result.worst.phase_deg, "°") }}
      </span>
      <small>按正式窗口发射顺序编号，回放时最新包在上方。</small>
    </div>
    <small v-if="result.checks.length"
      >弱子载波 {{ result.weak_tones }} /
      {{
        result.tones
      }}。持续的深衰落可形成竖带，需关注同一子载波随时间的变化。</small
    >
    <details>
      <summary>指标说明 · {{ result.algorithm }}</summary>
      <p>
        一格对应一包中的一个子载波，幅度和相位同时异常只计一格。整包偏移也会计入受影响包。相邻突变按包间边界计数，单包尖峰可能产生两次突变。
      </p>
      <p>
        幅度跨度取整体幅度的 P95 与 P05
        之差。首尾漂移比较窗口首、尾各四分之一的中位幅度形状。
      </p>
      <p>
        形状和相位按包计算均方根误差，再取第 95
        百分位。相位只看强子载波，并扣除公共相位与线性斜率。缺少可用测量时显示「—」。
      </p>
    </details>
  </section>
</template>
<style scoped>
.metrics {
  display: grid;
  gap: 8px;
  margin-block: 8px;
  padding-bottom: 10px;
  border-bottom: 1px solid var(--line);
  font-variant-numeric: tabular-nums;
}
.assessment,
.locate {
  display: grid;
  gap: 3px;
  padding: 8px 10px;
  border-radius: 7px;
  background: var(--panel);
}
.stable {
  color: var(--success);
  background: var(--success-bg);
}
.review,
.insufficient {
  color: var(--warm);
  background: var(--warn-bg);
}
.retake {
  color: var(--bad);
  background: var(--bad-bg);
}
ul {
  list-style: none;
  padding: 0;
  margin: 0;
  font-size: 12px;
}
li {
  display: flex;
  align-items: baseline;
  flex-wrap: wrap;
  gap: 3px 8px;
  padding: 4px 0;
  border-bottom: 1px solid var(--line);
}
li span:nth-child(2) {
  color: var(--muted);
}
li b {
  padding: 1px 6px;
  border-radius: 4px;
  margin-left: auto;
}
p {
  font-size: 12px;
  color: var(--muted);
  margin-top: 5px;
}
summary {
  cursor: pointer;
  color: var(--accent);
}
</style>
