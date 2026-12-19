<script setup lang="ts">
import { ref, watch, onMounted, onUnmounted } from "vue";
import { Play, Pause } from "lucide-vue-next";
const props = defineProps<{ path: string; total?: number }>();
const panel = ref<HTMLIFrameElement>(),
  height = ref(800),
  frozen = ref(false),
  end = ref(props.total || 0),
  play = ref(false);
function sync() {
  panel.value?.contentWindow?.postMessage(
    { type: "plot", frozen: frozen.value, end: end.value },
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
watch([frozen, end], sync);
</script>
<template>
  <section class="waves">
    <div class="tools">
      <strong>{{ total ? "归档回放" : "实时预览" }}</strong>
      <template v-if="total"
        ><input
          aria-label="回放至第几包"
          type="range"
          min="1"
          :max="total"
          v-model.number="end"
          @input="play = false"
        /><span>{{ end }} / {{ total }}</span></template
      >
      <span v-else class="grow">仅影响显示</span>
      <button @click="toggle">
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
    <iframe
      title="CSI 波形"
      :src="'/api/v1/' + path + '/plots'"
      :style="{ height: height + 'px' }"
      @load="sync"
      ref="panel"
    />
  </section>
</template>
<style scoped>
.waves {
  background: #0b111b;
  color: #deebf8;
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
  accent-color: #65dbcc;
}
.tools span {
  color: #9eb4ca;
  font-size: 12px;
}
.tools button {
  color: #66deca;
  border: 1px solid #335c64;
}
.tools button:hover {
  background: #183638;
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
}
</style>
