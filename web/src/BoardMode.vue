<script setup lang="ts">
import { computed, onUnmounted, ref } from "vue";
import { api, requestId } from "./api";
type Capability = {
  configured: boolean;
  via?: string | null;
  available: boolean;
  version: number;
  boot_id: string | null;
  application: "csi" | "iq" | null;
  reason: string | null;
  operation_id: string | null;
  can_switch: boolean;
  other_elf: string | null;
  running_elf: string | null;
};
const props = defineProps<{ deviceId: string; name: string }>();
const cap = ref<Capability>(),
  pending = ref(false),
  note = ref(""),
  confirming = ref(false),
  failed = ref(false);
const target = computed(() => (cap.value?.application === "iq" ? "csi" : "iq"));
let closed = false;
onUnmounted(() => {
  closed = true;
});
async function check(probe = false) {
  if (probe)
    return api<Capability>("devices/" + props.deviceId + "/probe-bridge", {});
  return api<Capability>("devices/" + props.deviceId + "/capabilities");
}
async function update(change = false) {
  if (pending.value) return;
  pending.value = true;
  note.value = "";
  failed.value = false;
  confirming.value = false;
  try {
    const prior = cap.value;
    if (change && !prior?.can_switch) return;
    let operation = change ? requestId() : "";
    if (change) {
      note.value = "正在核对板卡和镜像…";
      await api("mode-operations", {
        operation_id: operation,
        targets: [
          {
            device_id: props.deviceId,
            version: prior!.version,
            boot_id: prior!.boot_id,
            target: target.value,
          },
        ],
      });
    } else {
      cap.value = await check(!!prior?.via);
      operation = cap.value.operation_id || "";
    }
    if (!operation) return;
    cap.value = undefined;
    while (!closed) {
      const r = await api("mode-operations/" + operation);
      if (r.state === "completed") {
        note.value = "切换完成，已核对新应用。";
        break;
      }
      if (r.state === "failed" || r.state === "isolated") {
        failed.value = true;
        note.value =
          (r.state === "isolated"
            ? "切换未确认，请检查板卡与控制路径。"
            : "切换失败。") + (r.error || "");
        break;
      }
      note.value = "切换中，等待板卡重新上线…";
      await new Promise((resolve) => setTimeout(resolve, 900));
    }
    if (!closed) cap.value = await check();
  } catch (e) {
    cap.value = undefined;
    failed.value = true;
    note.value =
      (e as Error).message +
      (change ? "。请重新核对应用状态，切勿重复提交。" : "");
  } finally {
    pending.value = false;
  }
}
</script>
<template>
  <details
    @toggle="
      ($event.target as HTMLDetailsElement).open && !cap && !pending && update()
    "
  >
    <summary>板载应用 · CSI / IQ</summary>
    <div class="stack">
      <small v-if="cap?.via"
        >CH11 无线桥 · {{ cap.via }} · 此处仅核对或切换应用。无线监听需在 IQ
        采集计划中另行核验。</small
      >
      <div class="row">
        <strong v-if="cap?.application"
          >{{ cap.application.toUpperCase() }} ·
          {{ cap.boot_id?.slice(-8) }}</strong
        >
        <button class="outline" :disabled="pending" @click="update()">
          {{ cap?.via ? "发送无线核验帧" : "核对应用" }}
        </button>
      </div>
      <small v-if="cap?.running_elf"
        >当前镜像 {{ cap.running_elf.slice(0, 16) }} · 另一槽
        {{ cap.other_elf?.slice(0, 16) || "未知" }}</small
      >
      <small v-if="cap?.reason">{{ cap.reason }}</small>
      <small
        v-if="
          !cap?.via &&
          (cap?.application === 'iq' || (cap?.configured && !cap.available))
        "
      >
        CSI 扫描会跳过 IQ 或尚未核验的双应用板。请接好 USB-UART，核对应用后切回
        CSI。
      </small>
      <p v-if="note" role="status" :class="{ bad: failed }">{{ note }}</p>
      <template v-if="cap?.can_switch">
        <button
          v-if="!confirming"
          class="outline"
          @click="confirming = true"
          :disabled="pending"
        >
          切换至 {{ target.toUpperCase() }}
        </button>
        <template v-else>
          <p>
            将重启 {{ name }}，进入 {{ target.toUpperCase() }}。切换后保持空闲。
          </p>
          <div class="row">
            <button @click="confirming = false">取消</button>
            <button class="primary" @click="update(true)" :disabled="pending">
              确认重启切换
            </button>
          </div>
        </template>
      </template>
    </div>
  </details>
</template>
<style scoped>
details {
  margin-top: 12px;
  font-size: 13px;
  --control: 34px;
}
summary {
  cursor: pointer;
  color: var(--accent);
  font-weight: 550;
}
.stack {
  padding-top: 10px;
  gap: 10px;
}
.bad {
  color: var(--bad);
}
</style>
