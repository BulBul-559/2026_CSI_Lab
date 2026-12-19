<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { busy } from "./api";
import type { Device, Mode } from "./planning";
const props = defineProps<{ devices: Device[]; modes: Mode[] }>();
const emit = defineEmits<{ start: [args: object] }>();
const ch = ref(11),
  tx = ref(2),
  rx = ref(-1),
  mode = ref(4),
  period = ref(10),
  ltf = ref("auto"),
  path = ref("usb");
const senders = computed(() =>
  props.devices.filter((d) => ch.value !== 157 || d.firmware_id !== 2),
);
const receivers = computed(() =>
  props.devices.filter((d) => d.firmware_id < 2 && d.firmware_id !== tx.value),
);
const choices = computed(() =>
  props.modes.filter((m) => m.channel === ch.value),
);
watch(ch, () => {
  mode.value = 4;
  if (ch.value === 157 && tx.value === 2) tx.value = 0;
});
watch(tx, () => {
  path.value = "usb";
  rx.value = tx.value === 2 ? -1 : 1 - tx.value;
});
function start() {
  const lanes = receivers.value.filter(
    (d) => rx.value === -1 || rx.value === d.firmware_id,
  );
  emit("start", {
    devices: {
      tx_device_id: props.devices.find((d) => d.firmware_id === tx.value)!
        .device_id,
      tx_path: path.value,
      rx: lanes.map((d) => ({
        role: d.firmware_id === 0 ? "A" : "B",
        device_id: d.device_id,
        path: "usb",
      })),
    },
    option: {
      channel: ch.value,
      mode_id: mode.value,
      period_us: Math.round(period.value * 1000),
      ltf: ltf.value,
    },
  });
}
</script>
<template>
  <form class="line" @submit.prevent="start">
    <label
      >信道<select v-model="ch">
        <option v-for="n in [1, 6, 11, 157]" :value="n">
          {{ n === 157 ? "5" : "2.4" }} GHz · CH {{ n }}
        </option>
      </select></label
    >
    <label
      >发射<select v-model="tx">
        <option v-for="d in senders" :value="d.firmware_id">
          {{ d.label }}
        </option>
      </select></label
    >
    <label
      >控制<select v-model="path">
        <option value="usb">USB</option>
        <option value="ethernet" v-if="tx === 2">RJ45</option>
        <option value="air">无线</option>
      </select></label
    >
    <label
      >接收<select v-model="rx">
        <option :value="-1" v-if="tx === 2">A + B</option>
        <option v-for="d in receivers" :value="d.firmware_id">
          {{ d.label }}
        </option>
      </select></label
    >
    <label
      >PHY<select v-model="mode">
        <option v-for="m in choices" :value="m.mode_id">{{ m.phy }}</option>
      </select></label
    >
    <label
      >训练字段<select v-model="ltf">
        <option value="auto">按帧选择</option>
        <option value="force_lltf">L-LTF</option>
      </select></label
    >
    <label
      >间隔 (ms)<input
        v-model.number="period"
        type="number"
        min="0.5"
        max="100"
        step="0.001"
        required
        style="width: 90px"
    /></label>
    <button class="primary" :disabled="busy || !devices.length">
      开始观测
    </button>
  </form>
</template>
