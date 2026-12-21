<script setup lang="ts">
import { computed, ref, watch } from "vue";
type IQ = { i: number[]; q: number[] };
const props = defineProps<{ freq: number[]; raw?: IQ | null; result: IQ }>();
const mode = ref<"phase" | "amp">("phase"),
  index = ref(0);
watch(
  () => props.freq.length,
  () => (index.value = 0),
);
function values(v: IQ) {
  return v.i.map((a, i) =>
    mode.value === "phase"
      ? a || v.q[i]
        ? (Math.atan2(v.q[i], a) * 180) / Math.PI
        : NaN
      : 20 * Math.log10(Math.hypot(a, v.q[i])),
  );
}
const a = computed(() => (props.raw ? values(props.raw) : [])),
  b = computed(() => values(props.result));
const low = computed(() =>
  mode.value === "phase"
    ? -180
    : Math.floor(
        Math.min(
          0,
          ...a.value.filter(Number.isFinite),
          ...b.value.filter(Number.isFinite),
        ),
      ),
);
const high = computed(() =>
  mode.value === "phase"
    ? 180
    : Math.ceil(
        Math.max(
          1,
          ...a.value.filter(Number.isFinite),
          ...b.value.filter(Number.isFinite),
        ),
      ),
);
const x = (i: number) =>
  (500 * (props.freq[i] - props.freq[0])) /
  (props.freq.at(-1)! - props.freq[0] || 1);
function line(z: number[]) {
  const y = (v: number) =>
    4 + (120 * (high.value - v)) / (high.value - low.value);
  return z
    .map((v, i) => {
      if (!Number.isFinite(v)) return "";
      const gap =
        !Number.isFinite(z[i - 1]) ||
        (mode.value === "phase" && Math.abs(v - z[i - 1]) > 180) ||
        Math.abs(x(i) - x(i - 1)) > 750 / (props.freq.length - 1);
      return (gap ? "M" : "L") + x(i).toFixed(2) + " " + y(v).toFixed(2);
    })
    .join(" ");
}
const label = (v: number) =>
  Number.isFinite(v)
    ? v.toFixed(2) + (mode.value === "phase" ? "°" : " dB")
    : "—";
function cursor(e: PointerEvent) {
  const rect = (e.currentTarget as SVGElement).getBoundingClientRect();
  const px = ((e.clientX - rect.left) * 500) / rect.width;
  index.value = props.freq.reduce(
    (best, _, i) => (Math.abs(x(i) - px) < Math.abs(x(best) - px) ? i : best),
    0,
  );
}
</script>
<template>
  <div class="response">
    <div class="line">
      <button :class="{ on: mode === 'phase' }" @click="mode = 'phase'">
        相位
      </button>
      <button :class="{ on: mode === 'amp' }" @click="mode = 'amp'">
        幅度
      </button>
      <span>{{ (freq[index] / 1e6).toFixed(5) }} MHz</span>
      <small
        >I {{ result.i[index].toPrecision(5) }} · Q
        {{ result.q[index].toPrecision(5) }}</small
      >
      <span v-if="raw" class="raw">原始 {{ label(a[index]) }}</span
      ><b>结果 {{ label(b[index]) }}</b>
    </div>
    <div class="trace">
      <small>{{ high }}<br />{{ low }}</small>
      <svg
        viewBox="0 0 500 128"
        preserveAspectRatio="none"
        @pointermove="cursor"
        @pointerdown="cursor"
      >
        <path d="M0 4H500 M0 64H500 M0 124H500" stroke="var(--line)" />
        <path :d="line(a)" stroke="var(--signal-raw)" />
        <path :d="line(b)" stroke="var(--signal-result)" />
        <path
          :d="'M' + x(index) + ' 0v128'"
          stroke="var(--muted)"
          stroke-dasharray="3 4"
        />
      </svg>
    </div>
    <div class="line">
      <small>{{ (freq[0] / 1e6).toFixed(4) }} MHz</small
      ><span class="grow" /><small
        >{{ (freq.at(-1)! / 1e6).toFixed(4) }} MHz</small
      >
    </div>
  </div>
</template>
<style scoped>
.line {
  display: flex;
  align-items: center;
  gap: 9px;
  flex-wrap: wrap;
}
.response {
  min-width: 0;
  font-size: 12px;
  font-variant-numeric: tabular-nums;
}
.trace {
  display: flex;
  gap: 5px;
}
.trace small {
  line-height: 121px;
  margin-top: -54px;
  height: 130px;
}
svg {
  flex: 1;
  min-width: 0;
  height: 132px;
  cursor: crosshair;
  fill: none;
  touch-action: pan-y;
}
path {
  vector-effect: non-scaling-stroke;
  stroke-width: 1.5;
}
.raw {
  color: var(--signal-raw);
}
b {
  color: var(--signal-result);
}
</style>
