<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { RefreshCw } from "lucide-vue-next";
import { api } from "./api";
const props = defineProps<{
  path?: string;
  tasks?: string[];
  roles?: string[];
  enabled?: boolean;
}>();
const emit = defineEmits<{ compatible: [ok: boolean] }>();
type Entry = {
  name?: string;
  label: string;
  radio: string;
  reason: string;
  allowed: boolean;
};
type Reference = {
  created_at: string | null;
  name: string;
  version: string;
  source: string;
  support: string;
  sha256: string | null;
  error: string;
};
type Template = {
  name: string;
  error: string;
  templates: Reference[];
  entries: Entry[];
};
const info = ref<Template>(),
  failure = ref(""),
  busy = ref(false);
const scope = computed(() => {
  const [type, id] = (props.path || "").split("/");
  if (type === "packages") return { package_id: id };
  if (type === "sessions") return { session_id: id };
  return { task_ids: props.tasks, roles: props.roles };
});
const valid = computed(
  () => info.value?.entries.filter((x) => x.allowed).length || 0,
);
const state = computed(() => {
  if (failure.value || info.value?.error) return "不可用";
  if (!info.value) return "核验中";
  const n = info.value.entries.length;
  if (!n) return "文件完整 · 未选配置";
  return n === valid.value
    ? "适用"
    : n === 1
      ? "不适用"
      : valid.value + " / " + n + " 项适用";
});
let revision = 0;
async function refresh() {
  const rev = ++revision;
  busy.value = true;
  failure.value = "";
  info.value = undefined;
  emit("compatible", false);
  try {
    const value = await api<Template>("calibration/inspect", scope.value);
    if (rev !== revision) return;
    info.value = value;
    emit(
      "compatible",
      !!value.entries.length &&
        valid.value === value.entries.length &&
        !value.error,
    );
  } catch (e) {
    if (rev === revision) failure.value = (e as Error).message;
  } finally {
    if (rev === revision) busy.value = false;
  }
}
watch(() => JSON.stringify(scope.value), refresh, { immediate: true });
</script>
<template>
  <details class="calibration">
    <summary>
      {{ info?.name || "固定相位模板 · HE20" }}
      <span
        :class="{
          warning:
            failure || info?.error || info?.entries.some((x) => !x.allowed),
        }"
        >{{ state }}</span
      >
    </summary>
    <div class="content">
      <div class="meta">
        <strong>{{
          enabled === undefined
            ? "参考模板"
            : enabled
              ? "已选择补偿"
              : "未选择补偿"
        }}</strong><button
          type="button"
          class="outline"
          :disabled="busy"
          @click="refresh"
        >
          <RefreshCw />重新核验
        </button>
      </div>
      <b v-if="failure || info?.error" class="warning">{{
        failure || info?.error
      }}</b>
      <template v-if="info">
        <ul v-if="info.entries.length">
          <li v-for="(e, i) in info.entries" :key="i">
            {{ e.label }} · {{ e.radio
            }}<span v-if="e.name"> · {{ e.name }}</span>
            <b :class="{ warning: !e.allowed }">{{
              e.allowed ? "适用" : "不适用 · " + e.reason
            }}</b>
          </li>
        </ul>
        <div v-for="ref in info.templates" :key="ref.source" class="reference">
          <strong>{{ ref.name }}</strong>
          <div>{{ ref.support }}</div>
          <div>
            {{ ref.source }} · {{ ref.version }} ·
            {{ ref.created_at || "建立日期未记录" }}
          </div>
          <code v-if="ref.sha256">系数 SHA-256 · {{ ref.sha256 }}</code>
        </div>
        <div>
          按实际收发板匹配模板。对 k = −122…−2、2…122 施加单位旋转，跳过中央 3
          槽。双路共用时保留对应频点的相位差，原始 CSI 不变。
        </div>
        <div>
          实测参考可能包含环境多径。曲线变平不能证明已分离出硬件响应，也不能保证双路相干。
        </div>
      </template>
    </div>
  </details>
</template>
<style scoped>
.calibration {
  background: var(--soft);
  color: var(--secondary);
  font-size: 13px;
  border: 1px solid var(--line);
  border-radius: 8px;
  min-width: 0;
  margin: 0.5rem 0;
  overflow-wrap: anywhere;
}
summary {
  cursor: pointer;
  padding: 7px 11px;
  color: var(--ink);
  font-weight: 600;
}
summary span,
b {
  color: var(--success);
  margin-left: 6px;
}
.warning {
  color: var(--warm);
}
.content {
  display: grid;
  gap: 7px;
  padding: 4px 12px 12px;
}
.meta {
  display: flex;
  align-items: center;
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 8px;
}
.reference {
  border-top: 1px solid var(--line);
  padding-top: 6px;
  overflow-wrap: anywhere;
}
ul {
  list-style: none;
  margin: 0;
  padding: 0;
  max-height: 180px;
  overflow: auto;
}
li {
  padding: 4px 0;
  border-bottom: 1px solid var(--line);
}
code {
  font-size: 12px;
}
</style>
