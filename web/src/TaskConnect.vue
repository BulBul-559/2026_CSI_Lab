<script setup lang="ts">
import { computed } from "vue";
import { Radio, AlertTriangle, RefreshCw } from "lucide-vue-next";
import { action, busy } from "./api";
import {
  inspect,
  useInventory,
  cacheTarget,
  refreshInventory,
} from "./devices";
import type { Task } from "./planning";
const props = defineProps<{ task: Task; cacheLimit?: number }>();
const emit = defineEmits<{ start: [args: object] }>();
const { data, issue } = useInventory();
const current = computed(() => inspect(props.task.radio, data.value));
const limit = computed(() =>
  cacheTarget(current.value.cached, props.cacheLimit),
);
const tooLarge = computed(
  () => limit.value != null && props.task.capture.target_count > limit.value,
);
function start() {
  emit("start", {
    task_id: props.task.task_id,
    task_version: props.task.version,
  });
}
</script>
<template>
  <div class="task-connect">
    <small v-if="!data">正在检查节点…</small>
    <small v-else>{{ current.labels.join("　") }}</small>
    <div
      v-if="issue || current.warnings.length || tooLarge"
      class="deviceNotice fault"
      role="alert"
    >
      <AlertTriangle />
      <div>
        <b>暂时无法连接</b><br />
        {{ issue || current.warnings.join(" · ") || "目标超出无线缓存上限"
        }}<br />
        {{
          tooLarge
            ? "请改用 USB 接收或降低目标。"
            : "请检查供电和连接后重新检测。"
        }}
        <button
          type="button"
          class="outline"
          :disabled="busy"
          @click="
            action(async () => {
              await refreshInventory();
            })
          "
        >
          <RefreshCw />重新检测
        </button>
      </div>
    </div>
    <small v-if="limit != null">
      无线缓存目标上限 {{ limit }} 包，录制结束后回传。
    </small>
    <button
      type="button"
      class="primary"
      :disabled="busy || !data || tooLarge || !!current.warnings.length"
      @click="start"
    >
      <Radio />连接任务设备
    </button>
  </div>
</template>
<style scoped>
.task-connect {
  width: 100%;
  display: grid;
  justify-items: start;
  gap: 8px;
  max-width: 100%;
  overflow-wrap: anywhere;
}
.task-connect > .primary {
  width: 100%;
  min-height: 46px;
}
</style>
