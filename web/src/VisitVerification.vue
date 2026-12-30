<script setup lang="ts">
import { Play, RefreshCw } from "lucide-vue-next";
import FieldReady from "./FieldReady.vue";

export type Check = {
  visit_id: string;
  can_start: boolean;
  fingerprint: string;
  lines: {
    line_id: string;
    can_start: boolean;
    items: { name: string; state: string; reason: string }[];
    paths: Record<string, { port: string; path: string }>;
    differences: {
      role: string;
      field: string;
      actual: string;
      expected: string;
    }[];
  }[];
};
defineProps<{
  simple: boolean;
  busy: boolean;
  lost: boolean;
  pathSummary: string;
  scan?: Check;
  changes: Check["lines"][number]["differences"];
  confirm: boolean;
  preview: boolean;
}>();
const accept = defineModel<boolean>("accept", { required: true });
const reason = defineModel<string>("reason", { required: true });
const emit = defineEmits<{ inspect: []; ready: [value: boolean]; begin: [] }>();
</script>
<template>
  <div :class="{ compact: simple }" class="stack verification">
    <div class="flow manualCheck">
      <button
        class="outline"
        :disabled="busy || !!lost"
        @click="emit('inspect')"
      >
        <RefreshCw />核验本站设备</button
      ><small>{{ pathSummary || "确认就绪时自动核验设备与接法" }}</small>
    </div>
    <template v-if="scan">
      <div v-if="!scan.can_start" class="fault" role="alert">
        <strong>暂时无法开始</strong>
        <div
          v-for="l in scan.lines.filter((x) => !x.can_start)"
          :key="l.line_id"
        >
          {{
            l.items
              .filter((i) => ["warning", "unknown", "fail"].includes(i.state))
              .map((i) => i.name + " · " + i.reason)
              .join(" · ")
          }}
        </div>
      </div>
      <template v-else>
        <div class="notice" v-if="changes.length">
          <p v-for="(d, i) in changes" :key="i">
            {{ d.role }} · {{ d.field }}　{{ d.expected }} → {{ d.actual }}
          </p>
          <label class="row"
            ><input
              type="checkbox"
              v-model="accept"
              @change="emit('ready', false)"
            />按当前接法继续</label
          >
        </div>
        <input
          class="visitMemo"
          placeholder="本站摆位备注（可选）"
          v-model.trim="reason"
        />
      </template>
    </template>
    <div class="startAction">
      <FieldReady
        :model-value="confirm"
        @update:model-value="emit('ready', $event)"
        :disabled="
          busy ||
          !!lost ||
          preview ||
          (!!changes.length && !!scan?.can_start && !accept)
        "
      />
      <button
        class="primary"
        :disabled="
          busy ||
          preview ||
          !scan?.can_start ||
          !confirm ||
          (!!changes.length && !accept) ||
          !!lost
        "
        @click="emit('begin')"
      >
        <Play />确认并开始本站
      </button>
    </div>
  </div>
</template>
<style scoped>
.startAction {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(auto-fit, minmax(min(235px, 100%), 1fr));
}
.compact.verification .manualCheck,
.compact .visitMemo {
  order: 1;
}
.compact .startAction {
  background: var(--panel);
  padding-block: 8px;
  border-block: 1px solid var(--line);
}
@media (max-width: 640px) {
  .compact .startAction {
    grid-template-columns: 1fr 1fr;
    gap: 6px;
    padding-block: 0;
    border: none;
  }
  .compact .startAction .primary {
    padding-inline: 4px;
    gap: 4px;
    font-size: 13px;
  }
}
.compact .primary {
  min-height: 48px;
}
@media (max-width: 640px) {
  .compact .primary {
    width: 100%;
  }
  .row {
    white-space: normal;
  }
  .flow {
    gap: 8px;
  }
}
</style>
