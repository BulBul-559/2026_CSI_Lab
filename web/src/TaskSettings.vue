<script setup lang="ts">
import { ref, computed } from "vue";
import { X } from "lucide-vue-next";
import { api, busy, action, type Site } from "./api";
import {
  compatible,
  directionName,
  type Device,
  type Task,
  type Capabilities,
} from "./planning";
const props = defineProps<{
  task: Task;
  devices: Device[];
  tx: Site[];
  capabilities: Capabilities;
  done: () => Promise<void>;
}>();
const emit = defineEmits<{ close: [] }>();
const r = props.task.radio;
const txId = ref(props.task.tx_site_id),
  signal = ref(r.channel + "." + r.mode_id);
const interval = ref(r.period_us / 1000),
  ltf = ref(r.ltf),
  target = ref(props.task.capture.target_count),
  settle = ref(props.task.capture.settle_ms / 1000);
const sender = ref(r.tx_device_id),
  rx = ref(r.rx.map((v) => ({ ...v, path: "auto" })));
const conflicts = computed(
  () =>
    new Set([sender.value, ...rx.value.map((x) => x.device_id)]).size !==
    rx.value.length + 1,
);
function save() {
  action(async () => {
    const [channel, mode_id] = signal.value.split(".").map(Number);
    await api(
      "tasks/" + props.task.task_id + "/settings",
      {
        tx_site_id: txId.value,
        signal: {
          channel,
          mode_id,
          period_us: Math.round(interval.value * 1000),
          ltf: ltf.value,
        },
        devices: { tx_device_id: sender.value, tx_path: "auto", rx: rx.value },
        capture: {
          target_count: target.value,
          settle_ms: Math.round(settle.value * 1000),
        },
      },
      "PUT",
      props.task.version,
    );
    await props.done();
    emit("close");
  });
}
</script>
<template>
  <div class="overlay">
    <form
      role="dialog"
      aria-label="修改任务参数"
      class="dialog stack"
      @submit.prevent="save"
    >
      <div class="row">
        <h2>修改任务参数</h2>
        <span class="grow" /><button
          type="button"
          aria-label="关闭"
          @click="emit('close')"
        >
          <X />
        </button>
      </div>
      <small
        >{{ directionName(r.direction) }} · 保留站次和 UE
        角色。已有录制历史的任务仅可修改名称，采集参数受保护。</small
      >
      <div class="pair">
        <label
          >BS 基站点<select v-model="txId">
            <option v-for="p in tx" :key="p.tx_site_id" :value="p.tx_site_id">
              {{ p.code }}
            </option>
          </select></label
        >
        <label
          >BS 基站设备<select v-model="sender">
            <option
              v-for="d in compatible(devices, 'BS', r.direction)"
              :key="d.device_id"
              :value="d.device_id"
            >
              {{ d.label }}
            </option>
          </select></label
        >
      </div>
      <div class="pair" v-for="p in rx" :key="p.role">
        <label
          >UE {{ p.role }} 终端设备<select v-model="p.device_id">
            <option
              v-for="d in compatible(devices, 'UE', r.direction)"
              :value="d.device_id"
              :key="d.device_id"
            >
              {{ d.label }}
            </option>
          </select></label
        >
        <label
          >用途<select v-model="p.purpose">
            <option value="target">目标</option>
            <option value="reference">参考</option>
          </select></label
        >
      </div>
      <small class="issue" v-if="conflicts">同一板卡不能同时承担多种角色</small>
      <label
        >信道与 PHY<select v-model="signal">
          <option
            v-for="m in capabilities.modes"
            :key="m.channel + '.' + m.mode_id"
            :value="m.channel + '.' + m.mode_id"
          >
            CH {{ m.channel }} · {{ m.phy }}
          </option>
        </select></label
      >
      <div class="pair">
        <label
          >发包间隔 (ms)<input
            type="number"
            required
            min="0.5"
            max="100"
            step=".001"
            v-model.number="interval"
        /></label>
        <label
          >训练字段<select v-model="ltf">
            <option value="auto">按帧选择 LTF</option>
            <option value="force_lltf">强制 L-LTF</option>
          </select></label
        >
        <label
          >每站有效包数（每组）<input
            type="number"
            min="1"
            :max="capabilities.count_limit"
            required
            v-model.number="target"
        /></label>
        <label
          >稳定等待 (秒)<input
            type="number"
            min="0"
            step=".001"
            required
            v-model.number="settle"
        /></label>
      </div>
      <button class="primary" :disabled="busy || conflicts">
        保存任务参数
      </button>
    </form>
  </div>
</template>
