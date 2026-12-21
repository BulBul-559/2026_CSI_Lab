<script setup lang="ts">
import { dark } from "./theme";
import { ref, watchEffect } from "vue";
const props = defineProps<{ data: any; row: number }>();
const emit = defineEmits<{ jump: [number] }>();
const canvas = ref<HTMLCanvasElement>(),
  amp = ref(false);
watchEffect(() => {
  const c = canvas.value,
    d = props.data;
  if (!c || !d) return;
  const w = d.frequencies_hz.length,
    h = d.valid_mask.length;
  c.width = w;
  c.height = h;
  const ctx = c.getContext("2d")!,
    im = ctx.createImageData(w, h);
  const peak = d.real.reduce(
    (p: number, x: number, i: number) => Math.max(p, Math.hypot(x, d.imag[i])),
    1e-30,
  );
  for (let i = 0; i < w * h; i++) {
    const x = d.real[i],
      y = d.imag[i];
    const t = amp.value
      ? Math.min(1, Math.max(0, 1 + Math.log10(Math.hypot(x, y) / peak) / 1.5))
      : (Math.atan2(y, x) + Math.PI) / (2 * Math.PI);
    const colors = amp.value
      ? [
          [34, 29, 84],
          [43, 101, 148],
          [21, 156, 143],
          [137, 202, 86],
          [253, 231, 37],
        ]
      : [
          [37, 52, 130],
          [27, 154, 165],
          [253, 231, 37],
          [58, 177, 103],
          [37, 52, 130],
        ];
    const j = Math.min(3, Math.floor(t * 4));
    for (let k = 0; k < 3; k++)
      im.data[4 * i + k] = d.tone_mask[i]
        ? colors[j][k] + (colors[j + 1][k] - colors[j][k]) * (4 * t - j)
        : dark.value
          ? 55
          : 192;
    im.data[4 * i + 3] = 255;
  }
  ctx.putImageData(im, 0, 0);
});
function jump(e: MouseEvent) {
  const box = canvas.value!.getBoundingClientRect();
  emit(
    "jump",
    Math.floor(
      ((e.clientY - box.top) / box.height) * props.data.valid_mask.length,
    ),
  );
}
</script>
<template>
  <div class="falls">
    <button @click="amp = !amp">
      {{ amp ? "相对幅度 · −30 至 0 dB" : "循环相位 · ±180°" }}</button><small
      >每行一帧 · 灰色为无效值 · 点击定位</small
    >
    <div class="strip">
      <canvas ref="canvas" @click="jump" />
      <div
        :style="{ top: (100 * (row + 0.5)) / data.valid_mask.length + '%' }"
      ></div>
    </div>
  </div>
</template>
<style scoped>
.strip {
  position: relative;
}
canvas {
  cursor: crosshair;
  display: block;
  width: 100%;
  height: 190px;
  image-rendering: pixelated;
}
.strip div {
  pointer-events: none;
  position: absolute;
  left: 0;
  right: 0;
  border-top: 1px solid white;
  box-shadow: 0 1px 1px #193149;
}
</style>
