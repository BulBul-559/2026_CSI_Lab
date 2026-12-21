<script setup lang="ts">
import { computed } from "vue";
import { Navigation } from "lucide-vue-next";
import { movement, type Target, type Origin } from "./movement";
const props = defineProps<{ points: Target[]; previous?: Origin }>();
const lines = computed(() => movement(props.points, props.previous));
function angle(dx: number, dy: number) {
  return (Math.atan2(-dx, dy) * 180) / Math.PI;
}
function roleName(role: string) {
  return role === "tx" ? "Tx" : "Rx " + role;
}
</script>
<template>
  <section class="guide" aria-label="移动指引">
    <div class="flow">
      <h3 class="row">
        <Navigation />{{
          lines.some((m) => m.before) ? "从上次确认位置出发" : "按计划摆位"
        }}
      </h3>
      <span class="grow" /><small>X 北 · Y 东 · Z 上　单位 m</small>
    </div>
    <div class="targets">
      <div
        v-for="m in lines"
        :key="m.p.role"
        class="target"
        :class="{ moving: m.moving }"
      >
        <svg v-if="m.steps.length" viewBox="0 0 106 106" aria-hidden="true">
          <path
            d="M53 15V91M15 53H91"
            stroke="currentColor"
            opacity=".28"
            stroke-dasharray="3 3"
          />
          <text x="53" y="11">北</text>
          <text x="100" y="57">东</text>
          <g
            :transform="'rotate(' + angle(m.dx, m.dy) + ' 53 53)'"
            stroke="currentColor"
            stroke-width="2.5"
          >
            <circle cx="22" cy="53" r="5" fill="none" />
            <path d="M27 53H78M57 47L64 53L57 59" fill="none" />
            <circle cx="84" cy="53" r="5" fill="currentColor" />
          </g>
          <text x="53" y="104">{{ m.p.code }}</text>
        </svg>
        <div>
          <strong>{{ roleName(m.p.role) }} · {{ m.p.code }}</strong>
          <small v-if="m.p.label">{{ m.p.label }}</small>
          <b v-if="m.before && m.before.role !== m.p.role">
            {{ roleName(m.before.role) }} → {{ roleName(m.p.role) }}
          </b>
          <b v-if="m.before">{{ m.text }}</b>
          <small v-if="m.before && m.moving"
            >{{ m.before.measured ? "上站实测" : "上站确认计划" }}
            {{ m.before.code }} · {{ m.before.xyz_m.join(" / ") }}</small
          >
          <span>目标 {{ m.p.xyz_m.join(" / ") }}</span>
          <small v-if="m.before">{{ m.note }}</small>
          <small v-if="m.fromDirection">上站朝向 {{ m.fromDirection }}</small>
          <small v-if="m.targetDirection"
            >目标朝向 {{ m.targetDirection }}</small
          >
          <small v-else-if="!m.before">朝向待现场核对</small>
        </div>
      </div>
    </div>
    <small v-if="lines.some((m) => m.steps.length)"
      >空心为起点，实心为目标。方向仅供参考，请避开障碍。</small
    >
    <small v-if="lines.some((m) => !m.before)"
      >请核对高度和朝向后再确认到位。</small
    >
  </section>
</template>
<style scoped>
.guide,
.target > div {
  display: grid;
  gap: 6px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.targets {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(260px, 100%), 1fr));
  gap: 9px;
}
.target {
  display: flex;
  align-items: center;
  gap: 8px;
  background: var(--soft);
  border-radius: 10px;
  padding: 12px;
  font-size: 14px;
  font-variant-numeric: tabular-nums;
}
.target b {
  font-size: 16px;
}
.moving {
  box-shadow: 0 0 0 1px var(--action) inset;
}
.moving b,
.moving svg {
  color: var(--action);
}
.target svg {
  width: clamp(70px, 11vw, 96px);
  height: auto;
  flex-shrink: 0;
}
.guide h3 {
  font-size: 15px;
}
.guide h3 svg {
  height: 18px;
  width: 18px;
}
.target:not(.moving) > div {
  display: flex;
  flex-wrap: wrap;
  column-gap: 14px;
  row-gap: 1px;
  align-items: center;
}
.target:not(.moving) b {
  font-size: 13px;
  color: var(--secondary);
}
.target:not(.moving) small {
  flex-basis: 100%;
}
@media (max-width: 640px) {
  .target {
    padding: 9px 11px;
  }
  .target .row {
    gap: 6px;
  }
  .targets {
    gap: 6px;
  }
  .target:not(.moving) span {
    font-size: 13px;
  }
}
text {
  text-anchor: middle;
  fill: currentColor;
  font: 600 11px sans-serif;
}
</style>
