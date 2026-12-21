<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { busy } from "./api";
import { inspect, onlineLinks, useInventory, paths } from "./devices";
import type { Device, Mode } from "./planning";
const props = defineProps<{ devices: Device[]; modes: Mode[] }>();
const emit = defineEmits<{ start: [args: object] }>();
const { data, issue } = useInventory();
const routes = (id: number) =>
  onlineLinks(data.value?.devices.find((d) => d.firmware_id === id));
const wired = (id: number) => routes(id).some((l) => l.path === "usb");
const ch = ref(11),
  tx = ref(2),
  rx = ref(-1),
  mode = ref(4),
  period = ref(10),
  ltf = ref("auto");
const senders = computed(() =>
  props.devices.filter((d) => ch.value !== 157 || d.firmware_id !== 2),
);
const receivers = computed(() =>
  props.devices.filter((d) => d.firmware_id < 2 && d.firmware_id !== tx.value),
);
const choices = computed(() =>
  props.modes.filter((m) => m.channel === ch.value),
);
const wiredIds = computed(() =>
  receivers.value.filter((d) => wired(d.firmware_id)).map((d) => d.firmware_id),
);
let selectedReceiver = false;
watch(wiredIds, () => {
  if (!selectedReceiver && wiredIds.value.length === 1)
    rx.value = wiredIds.value[0];
});
watch(ch, () => {
  mode.value = 4;
  if (ch.value === 157 && tx.value === 2) tx.value = 0;
});
watch(tx, () => {
  selectedReceiver = false;
  rx.value =
    tx.value === 2
      ? wiredIds.value.length === 1
        ? wiredIds.value[0]
        : -1
      : 1 - tx.value;
});
const setup = computed(() => ({
  tx_device_id:
    props.devices.find((d) => d.firmware_id === tx.value)?.device_id || "",
  rx: receivers.value
    .filter((d) => rx.value === -1 || rx.value === d.firmware_id)
    .map((d) => ({
      role: d.firmware_id === 0 ? "A" : "B",
      device_id: d.device_id,
    })),
}));
const current = computed(() => inspect(setup.value, data.value));
function start() {
  emit("start", {
    devices: setup.value,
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
      >接收<select v-model="rx" @change="selectedReceiver = true">
        <option :value="-1" v-if="tx === 2" :disabled="wiredIds.length < 2">
          A + B
        </option>
        <option
          v-for="d in receivers"
          :value="d.firmware_id"
          :disabled="!wired(d.firmware_id)"
        >
          {{ d.label }} ·
          {{
            routes(d.firmware_id)
              .map((l) => paths[l.path])
              .join(" / ") || "离线"
          }}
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
    <button
      class="primary"
      :disabled="
        busy ||
        !devices.length ||
        !wiredIds.length ||
        !!current.warnings.length ||
        !!current.cached.length
      "
    >
      开始观测
    </button>
    <small v-if="issue">{{ issue }}</small>
    <small v-else-if="data">{{
      current.warnings.length
        ? current.warnings.join(" · ")
        : current.labels.join("　")
    }}</small>
    <small
      v-if="
        receivers.some((d) =>
          routes(d.firmware_id).some((l) => l.path === 'cache'),
        )
      "
      >无线缓存板在正式录制结束后回传，实时观测只显示 USB 接收板。</small
    >
  </form>
</template>
