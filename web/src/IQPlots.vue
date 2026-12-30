<script setup lang="ts">
import { ref, onMounted, onUnmounted, watch } from "vue";
import { dark } from "./theme";

export type IQResult = {
  duration_ms: number;
  sample_count: number;
  rate_hz: number;
  center_hz: number;
  crc32: string;
  verified: boolean;
  order: string;
  sha256: string;
  waveform: {
    time_ms: number[];
    i_min: number[];
    i_max: number[];
    q_min: number[];
    q_max: number[];
  };
  spectrum: { freq_hz: number[]; dbfs: number[] };
  stft: {
    freq_hz: number[];
    time_ms: number[];
    dbfs: number[][];
    nfft: number;
  };
  quality: {
    warnings: string[];
    rms_dbfs: number;
    dc_i: number;
    dc_q: number;
    clip_ratio: number;
    imbalance_db: number;
  };
};
const props = defineProps<{ data: IQResult }>();
const charts = ref<HTMLDivElement>();
const names = ["时域包络", "平均频谱", "时频图"];
function draw() {
  const data = props.data;
  charts.value?.querySelectorAll("canvas").forEach((canvas, index) => {
    const w = canvas.clientWidth,
      h = canvas.clientHeight;
    if (!w || !h) return;
    const scale = window.devicePixelRatio || 1;
    canvas.width = Math.round(w * scale);
    canvas.height = Math.round(h * scale);
    const ctx = canvas.getContext("2d")!;
    ctx.scale(scale, scale);
    const css = getComputedStyle(canvas);
    const color = (name: string) => css.getPropertyValue("--" + name).trim();
    const x = 42,
      y = 12,
      dx = w - x - 15,
      dy = h - y - 26;
    const time = index === 0,
      heat = index === 2;
    const dbFloor = -100;
    const hz = data.spectrum.freq_hz;
    const left = time ? 0 : hz[0] / 1e6,
      right = time ? data.duration_ms : hz[hz.length - 1] / 1e6;
    const top = heat ? 0 : time ? 128 : 10,
      bottom = heat ? data.duration_ms : time ? -128 : dbFloor;
    const label = (v: number) => String(+v.toPrecision(4));
    ctx.fillStyle = color("secondary");
    ctx.font = '11px "Segoe UI",sans-serif';
    ctx.textBaseline = "middle";
    for (let tick = 0; tick <= 4; tick++) {
      const fy = y + (dy * tick) / 4;
      ctx.textAlign = "right";
      ctx.fillText(label(top + ((bottom - top) * tick) / 4), x - 6, fy, x - 6);
      ctx.textAlign = tick === 4 ? "right" : tick === 0 ? "left" : "center";
      ctx.fillText(
        label(left + ((right - left) * tick) / 4),
        x + (dx * tick) / 4,
        h - 10,
        dx / 4,
      );
      ctx.fillStyle = color("line");
      ctx.fillRect(x, fy, dx, 1);
      ctx.fillStyle = color("secondary");
    }
    if (heat) {
      const pixels = document.createElement("canvas");
      pixels.width = hz.length;
      pixels.height = data.stft.dbfs.length;
      const dest = pixels.getContext("2d")!,
        img = dest.createImageData(pixels.width, pixels.height);
      const stops = [
        [14, 26, 61],
        [33, 78, 143],
        [40, 164, 187],
        [248, 222, 106],
      ];
      data.stft.dbfs.forEach((row, r) =>
        row.forEach((v, c) => {
          const pos = Math.max(0, Math.min(3, (v + 90) / 30)),
            k = Math.min(2, Math.floor(pos));
          const off = 4 * (r * pixels.width + c);
          for (let j = 0; j < 3; j++)
            img.data[off + j] =
              stops[k][j] + (pos - k) * (stops[k + 1][j] - stops[k][j]);
          img.data[off + 3] = 255;
        }),
      );
      dest.putImageData(img, 0, 0);
      ctx.imageSmoothingEnabled = false;
      ctx.drawImage(pixels, x, y, dx, dy);
      return;
    }
    const py = (a: number) =>
      y + dy * Math.max(0, Math.min(1, (top - a) / (top - bottom)));
    if (time) {
      const { i_min, i_max, q_min, q_max } = data.waveform;
      ctx.globalAlpha = 0.68;
      for (const [low, high, c] of [
        [i_min, i_max, "action"],
        [q_min, q_max, "signal-raw"],
      ] as const) {
        ctx.fillStyle = color(c);
        low.forEach((v, i) =>
          ctx.fillRect(
            x + (dx * i) / low.length,
            py(high[i]),
            Math.max(1, dx / low.length),
            Math.max(1, py(v) - py(high[i])),
          ),
        );
      }
    } else {
      ctx.strokeStyle = color("action");
      ctx.lineWidth = 1.5;
      ctx.beginPath();
      data.spectrum.dbfs.forEach((v, i) =>
        ctx.lineTo(x + (i * dx) / Math.max(1, hz.length - 1), py(v)),
      );
      if (hz.length === 1) ctx.lineTo(x + dx, py(data.spectrum.dbfs[0]));
      ctx.stroke();
    }
  });
}
const observer = new ResizeObserver(draw);
onMounted(() => {
  observer.observe(charts.value!);
  draw();
});
onUnmounted(() => observer.disconnect());
watch([() => props.data, dark], draw, { flush: "post" });
</script>
<template>
  <div class="iqPlots" ref="charts">
    <section class="paper" v-for="(name, i) in names" :key="name">
      <div class="flow">
        <h2>{{ name }}</h2>
        <small v-if="i === 0"><b>I</b> · <b>Q</b>　ADC 码值 / 时间 (ms)</small>
        <small v-else-if="i === 1">dBFS / 相对中心频率 (MHz)</small>
        <small v-else
          >时间 (ms) / 相对中心频率 (MHz) · {{ data.stft.nfft }} 点 FFT ·
          分窗峰值</small
        >
        <small v-if="i === 2" class="scale">−90 <i /> 0 dBFS</small>
      </div>
      <canvas :aria-label="name" role="img" />
    </section>
  </div>
</template>
<style scoped>
.iqPlots {
  display: grid;
  gap: 16px;
  grid-template-columns: repeat(2, minmax(0, 1fr));
}
section:last-child {
  grid-column: 1/-1;
}
canvas {
  display: block;
  width: 100%;
  height: 195px;
  margin-top: 14px;
}
section:last-child canvas {
  height: 250px;
}
.scale {
  margin-left: auto;
}
.scale i {
  display: inline-block;
  width: 95px;
  height: 8px;
  background: linear-gradient(90deg, #0e1a3d, #214e8f, #28a4bb, #f8de6a);
}
b {
  color: var(--action);
}
b + b {
  color: var(--signal-raw);
}
@media (max-width: 800px) {
  .iqPlots {
    grid-template-columns: minmax(0, 1fr);
  }
  .paper {
    padding: 14px;
  }
}
</style>
