<script setup lang="ts">
import { computed, ref } from "vue";
import { X } from "lucide-vue-next";
import { busy } from "./api";
import { labels, type Run } from "./useFieldConsole";
import TransferProgress from "./TransferProgress.vue";

const props = defineProps<{ run: Run; cached: string[]; readOnly?: boolean }>();
const emit = defineEmits<{ cancel: [reason: string] }>();
const cancelReason = ref("");
function stopGroup() {
  if (
    !props.readOnly &&
    cancelReason.value.trim() &&
    window.confirm("确认中止当前录制？已触发的数据将保留为不完整记录。")
  )
    emit("cancel", cancelReason.value.trim());
}
const stages = ["settling", "arming", "recording", "draining", "finalizing"];
const phase = computed(() => stages.indexOf(props.run.state));
const ratio = computed(() => {
  const r = props.run;
  if (r.state === "settling" && r.settle_ms > 0)
    return Math.max(0, 1 - r.remaining_ms / r.settle_ms);
  if (
    r.state === "draining" ||
    r.state === "finalizing" ||
    r.state === "arming" ||
    (r.state === "recording" && props.cached.length && !r.matched)
  )
    return undefined;
  return Math.min(1, (r.matched || 0) / r.target_count);
});
</script>
<template>
  <section class="recording panelBox" aria-label="录制状态">
    <ol>
      <li
        v-for="(s, i) in stages"
        :key="s"
        :class="{ done: i < phase }"
        :aria-current="i === phase ? 'step' : undefined"
      >
        {{ labels[s] }}
      </li>
    </ol>
    <div class="line">
      <strong v-if="run.intent">正在取消录制</strong>
      <strong v-else-if="run.state === 'settling'"
        >剩余 {{ (run.remaining_ms / 1000).toFixed(1) }} 秒</strong
      >
      <template v-else>
        <strong
          >目标 {{ run.target_count }}
          {{ run.count_unit === "pair" ? "对" : "包" }}</strong
        >
        <span
          v-if="
            run.count_unit === 'pair' &&
            run.package_id &&
            (!cached.length || run.matched)
          "
          >已配对 {{ run.matched || 0 }} 对</span
        >
        <span v-for="i in run.transfer ? [] : run.items" :key="i.role"
          >{{ i.role }} 路已入库 {{ i.record_count }} 包</span
        >
      </template>
      <span class="grow" />
      <details v-if="!readOnly && !run.intent && run.state !== 'finalizing'">
        <summary>取消本次</summary>
        <div class="line">
          <input
            placeholder="取消原因"
            v-model="cancelReason"
            maxlength="160"
          />
          <button
            class="outline"
            :disabled="busy || !cancelReason.trim()"
            @click="stopGroup"
          >
            <X />取消录制
          </button>
        </div>
      </details>
    </div>
    <TransferProgress v-if="run.transfer" :run="run" />
    <progress v-else aria-label="录制目标进度" :max="1" :value="ratio" />
    <small v-if="cached.length"
      >{{
        cached.join("、")
      }}
      路使用板端缓存，回传和封存结束后可回放。请保持供电。</small
    >
    <small v-else-if="run.package_id"
      >按已入库数据统计，封存后确定正式窗口。</small
    >
  </section>
</template>
<style scoped>
.recording.panelBox {
  gap: 9px;
}
ol {
  display: flex;
  gap: 5px;
  list-style: none;
  padding: 0;
  margin: 0;
}
li {
  flex: 1;
  background: var(--soft);
  border-radius: 5px;
  text-align: center;
  padding: 6px 0;
  font-weight: 600;
  font-size: 13px;
  color: var(--secondary);
}
li.done {
  color: var(--success);
  background: var(--success-bg);
}
li[aria-current] {
  background: var(--action);
  color: var(--on-action);
}
summary {
  color: var(--bad);
  cursor: pointer;
}
details .line {
  margin-top: 6px;
}
input {
  flex: 1 1 120px;
}
progress {
  height: 9px;
}
@media (max-width: 600px) {
  ol {
    gap: 3px;
  }
  li {
    font-size: 11px;
    font-weight: 500;
    line-height: 1.2;
    display: grid;
    place-items: center;
  }
  .line {
    font-size: 12px;
  }
}
</style>
