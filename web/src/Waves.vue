<script setup lang="ts">
import CalibrationCard from "./CalibrationCard.vue";
import { dark } from "./theme";
import { computed, ref, watch, onMounted, onUnmounted } from "vue";
import { Play, Pause } from "lucide-vue-next";
const props = defineProps<{
  path: string;
  total?: number;
  field?: boolean;
  mixed?: boolean;
  unit?: string;
  incomplete?: boolean;
}>();
const panel = ref<HTMLIFrameElement>(),
  height = ref(800),
  frozen = ref(false),
  end = ref(props.total || 0),
  play = ref(false);
const played = computed(() => {
  const total = props.total || 0;
  return total > 1 ? ((end.value - 1) / (total - 1)) * 100 + "%" : "100%";
});
function sync() {
  panel.value?.contentWindow?.postMessage(
    {
      type: "plot",
      theme: dark.value ? "dark" : "light",
      frozen: frozen.value,
      end: end.value,
    },
    location.origin,
  );
}
function size(e: MessageEvent) {
  if (
    e.origin === location.origin &&
    e.source === panel.value?.contentWindow &&
    e.data?.type === "plot-height"
  )
    height.value = Math.min(12000, Math.ceil(e.data.height) + 14);
}
function toggle() {
  if (!props.total) {
    frozen.value = !frozen.value;
    return;
  }
  if (end.value >= props.total) end.value = 1;
  play.value = !play.value;
}
let timer: number;
onMounted(() => {
  window.addEventListener("message", size);
  timer = window.setInterval(() => {
    if (!props.total || !play.value) return;
    end.value = Math.min(props.total, end.value + Math.ceil(props.total / 100));
    if (end.value === props.total) play.value = false;
  }, 300);
});
onUnmounted(() => {
  clearInterval(timer);
  window.removeEventListener("message", size);
});
watch([frozen, end, dark], sync);
</script>
<template>
  <section class="waves" :class="{ compact: field }">
    <div class="tools">
      <strong>{{ total ? "归档回放" : "实时预览" }}</strong>
      <template v-if="total"
        ><input
          aria-label="回放至第几包"
          type="range"
          :min="total === 1 ? 0 : 1"
          :max="total"
          :disabled="total === 1"
          :style="{ '--played': played }"
          v-model.number="end"
          @input="play = false"
        /><span
          >{{ incomplete ? "未收全" : "正式窗口" }} · {{ end }} / {{ total }}
          {{ unit }}</span
        ></template
      >
      <span v-else class="grow">仅影响显示</span>
      <button class="primary" @click="toggle" :disabled="total === 1">
        <Pause v-if="total ? play : !frozen" /><Play v-else />{{
          total
            ? play
              ? "暂停回放"
              : "自动播放"
            : frozen
              ? "继续显示"
              : "暂停显示"
        }}
      </button>
    </div>
    <CalibrationCard :path="path" />
    <iframe
      title="CSI 波形"
      :src="
        '/api/v1/' +
        path +
        '/plots' +
        (field ? '?field=1' + (mixed && !total ? '&mixed=1' : '') : '')
      "
      :style="{ height: height + 'px' }"
      @load="sync"
      ref="panel"
    />
  </section>
</template>
<style scoped>
.waves {
  background: var(--panel);
  border: 1px solid var(--line);
  color: var(--ink);
  border-radius: 14px;
  padding: 12px 18px;
  min-width: 0;
}
.tools {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px;
}
.tools input {
  flex: 1;
  min-width: 85px;
  appearance: none;
  height: 32px;
  margin: 0;
  padding: 0;
  border: 0;
  background: transparent;
  cursor: pointer;
  --track: linear-gradient(
    to right,
    var(--accent) var(--played),
    var(--line) var(--played)
  );
}
.tools input::-webkit-slider-runnable-track {
  height: 6px;
  border-radius: 3px;
  background: var(--track);
}
.tools input::-moz-range-track {
  height: 6px;
  border-radius: 3px;
  background: var(--track);
}
.tools input::-webkit-slider-thumb {
  appearance: none;
  width: 16px;
  height: 16px;
  margin-top: -5px;
  border-radius: 50%;
  background: var(--accent);
}
.tools input::-moz-range-thumb {
  width: 16px;
  height: 16px;
  border: 0;
  border-radius: 50%;
  background: var(--accent);
}
.tools span {
  color: var(--secondary);
  font-size: 12px;
}
iframe {
  border: none;
  display: block;
  width: 100%;
}
@media (max-width: 600px) {
  .waves {
    padding: 10px;
  }
  .tools {
    gap: 6px;
  }
  .tools button {
    padding: 5px;
  }
  .compact .tools:has(input) {
    display: grid;
    grid-template-columns: 1fr auto auto;
    gap: 2px 6px;
  }
  .compact .tools input {
    grid-column: 1/-1;
    grid-row: 2;
    margin: 0;
  }
  .compact .tools button {
    font-size: 12px;
  }
  .compact .tools strong {
    font-size: 13px;
  }
}
</style>
