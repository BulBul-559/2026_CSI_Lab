<script setup lang="ts">
import { computed } from "vue";
import { sceneRole } from "./joint";
import { movement, type Target, type Origin } from "./movement";
const props = defineProps<{ points: Target[]; previous?: Origin }>();
const lines = computed(() => movement(props.points, props.previous));
</script>
<template>
  <section class="guide" aria-label="移动指引">
    <div class="flow">
      <h3 class="row">
        {{ lines.some((m) => m.before) ? "从上次确认位置出发" : "按计划摆位" }}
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
        <div>
          <strong>{{ sceneRole(m.p.role) }} · {{ m.p.code }}</strong>
          <small v-if="m.p.label">{{ m.p.label }}</small>
          <b v-if="m.before && m.before.role !== m.p.role">
            {{ sceneRole(m.before.role) }} → {{ sceneRole(m.p.role) }}
          </b>
          <b v-if="m.before">{{ m.text }}</b>
          <small v-if="m.before && m.moving"
            >{{ m.before.measured ? "上站实测" : "上站确认计划" }}
            {{ m.before.code }} · {{ m.before.xyz_m.join(" / ") }}</small
          >
          <span>目标 {{ m.p.xyz_m.join(" / ") }}</span>
          <small v-if="m.before && m.moving">{{ m.note }}</small>
          <small v-if="m.fromDirection">上站朝向 {{ m.fromDirection }}</small>
          <small v-if="m.targetDirection"
            >目标朝向 {{ m.targetDirection }}</small
          >
          <small v-else-if="!m.before">朝向待现场核对</small>
        </div>
      </div>
    </div>
    <small v-if="lines.some((m) => m.steps.length)"
      >方向仅供参考，请避开障碍。</small
    >
    <small v-if="lines.some((m) => !m.before)"
      >请核对高度和朝向后再确认到位。</small
    >
  </section>
</template>
<style scoped>
.guide {
  display: grid;
  gap: 6px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.guide h3 {
  font-size: 13px;
  margin: 0;
}
.targets {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(240px, 100%), 1fr));
  gap: 6px;
}
.target {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  background: var(--soft);
  padding: 6px 10px;
  border-radius: 7px;
}
.target > div {
  display: flex;
  align-items: baseline;
  gap: 1px 10px;
  flex-wrap: wrap;
}
.target b,
.target strong {
  color: var(--secondary);
  font-weight: 600;
}
.target.moving {
  border-left: 3px solid var(--action);
  background: var(--shade);
}
.target.moving b,
.target.moving strong {
  color: var(--action);
}
.target.moving b {
  font-size: 14px;
}
.guide .flow {
  gap: 4px;
}
.guide small {
  line-height: 1.4;
}
</style>
