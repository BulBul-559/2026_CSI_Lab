<script setup lang="ts">
import { watch, ref } from "vue";
import { SlidersHorizontal } from "lucide-vue-next";
import { useFieldPrompts, promptTypes } from "./useFieldPrompts";
import type { Run } from "./useFieldConsole";
const shown = ref(false);
const simple = defineModel<boolean>("simple", { required: true }),
  map = defineModel<boolean>("map", { required: true }),
  advance = defineModel<boolean>("advance", { required: true }),
  onlyNew = defineModel<boolean>("onlyNew", { required: true });
const props = defineProps<{
  run?: Run | null;
  owned: boolean;
  lost: boolean;
  fault?: string;
  scope: string;
}>();
const {
  tone,
  vibration,
  awake,
  flags,
  audioNote,
  vibrationNote,
  powerNote,
  lastMessage,
  canWake,
  canVibrate,
  enableAudio,
  updatePower,
  silence,
  stage,
  sealed,
  signal,
} = useFieldPrompts();
watch(
  () => [props.run, props.lost, props.owned] as const,
  ([run, lost, owned], old) => {
    if (run && owned) stage(run, lost || !!old?.[1]);
  },
  { immediate: true },
);
watch(
  () => props.fault,
  (now) => {
    if (now && props.owned)
      signal("fault", props.run?.run_id || props.scope + now);
  },
);
watch(
  () => props.scope,
  () => (lastMessage.value = ""),
);
defineExpose({ signal, sealed });
</script>
<template>
  <div class="fieldSettings">
    <div class="flow">
      <div class="displays" role="group" aria-label="现场显示模式">
        <button :aria-pressed="simple" @click="simple = true">简洁</button>
        <button :aria-pressed="!simple" @click="simple = false">专业</button>
      </div>
      <small class="grow" role="status">{{
        lastMessage ? "最近提示 · " + lastMessage : ""
      }}</small>
      <button class="outline" :aria-expanded="shown" @click="shown = !shown">
        <SlidersHorizontal />现场设置
      </button>
    </div>
    <section class="paper stack" v-if="shown" aria-label="现场提醒设置">
      <div class="flow">
        <b>移动指引</b>
        <div class="displays" role="group" aria-label="地图显示方式">
          <button :aria-pressed="map" @click="map = true">地图与文字</button>
          <button :aria-pressed="!map" @click="map = false">仅文字</button>
        </div>
      </div>
      <div class="flow">
        <b>队列</b>
        <label><input type="checkbox" v-model="onlyNew" />仅显示未采集</label>
        <label><input type="checkbox" v-model="advance" />通过后切站</label>
        <small>只切换提示，到位后仍需确认启动。</small>
      </div>
      <div class="flow">
        <b>本机提醒</b>
        <label
          ><input
            type="checkbox"
            v-model="tone"
            @change="enableAudio"
          />声音</label
        >
        <label
          ><input
            type="checkbox"
            v-model="vibration"
            @change="silence"
            :disabled="!canVibrate"
          />振动</label
        >
        <label
          ><input
            type="checkbox"
            v-model="awake"
            @change="updatePower"
            :disabled="!canWake"
          />屏幕常亮</label
        >
        <button
          class="link"
          v-if="canWake && awake && powerNote !== '常亮已开启'"
          @click="updatePower"
        >
          申请常亮
        </button>
      </div>
      <small role="status">{{
        [
          audioNote,
          canVibrate ? vibrationNote : "此浏览器不支持振动",
          canWake ? powerNote : "常亮需要安全连接和浏览器支持",
        ]
          .filter(Boolean)
          .join(" · ")
      }}</small>
      <div class="flow">
        <b>提示时机</b>
        <label v-for="(name, key) in promptTypes" :key="key"
          ><input type="checkbox" v-model="flags[key].value" />{{ name }}</label
        >
      </div>
      <small>相邻提示合并。请等本站所有配置通过后再移动设备。</small>
    </section>
  </div>
</template>
<style scoped>
.fieldSettings {
  display: grid;
  gap: 8px;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.displays {
  background: var(--soft);
  display: flex;
  border-radius: 9px;
  padding: 3px;
}
.displays button[aria-pressed="true"] {
  color: var(--action);
  background: var(--panel);
  box-shadow: 0 1px 3px #00153e17;
}
label {
  display: inline-flex;
  align-items: center;
  gap: 6px;
}
label,
button {
  min-width: 44px;
  min-height: 44px;
}
@media (max-width: 640px) {
  .flow {
    gap: 6px;
  }
  .flow small {
    order: 3;
  }
  .flow small:empty {
    display: none;
  }
  .flow button {
    padding-inline: 10px;
  }
  .flow > .outline {
    margin-left: auto;
  }
  .flow b {
    flex-basis: 100%;
  }
}
</style>
