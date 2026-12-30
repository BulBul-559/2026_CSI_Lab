<script setup lang="ts">
import { AlertTriangle, CircleCheck } from "lucide-vue-next";
defineProps<{
  stateMessage: string;
  online: boolean;
  isFault: boolean;
  queueNote: string;
}>();
</script>
<template>
  <div
    v-if="stateMessage || !online"
    class="deviceNotice stationNotice"
    :class="{ fault: isFault }"
    :role="isFault ? 'alert' : 'status'"
  >
    <AlertTriangle v-if="isFault" /><CircleCheck v-else />
    <div>
      <b>{{
        !online ? "Hub 连接中断" : isFault ? "设备或采集异常" : "连接状态"
      }}</b><br />{{ stateMessage || "正在重新连接…" }}
    </div>
  </div>
  <div v-if="queueNote" role="status" class="deviceNotice stationNotice">
    <CircleCheck />{{ queueNote }}
  </div>
</template>
