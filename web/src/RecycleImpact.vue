<script setup lang="ts">
import { computed, ref, onMounted } from "vue";
import { AlertTriangle } from "lucide-vue-next";
import {
  type CatalogMode,
  type Impact,
  affected,
  labels,
  bytesText,
} from "./catalog";

const props = defineProps<{
  kind: CatalogMode;
  title: string;
  impact: Impact;
  busy: boolean;
}>();
const emit = defineEmits<{ close: []; confirm: [] }>();
const reason = defineModel<string>("reason", { required: true });
const cancel = ref<HTMLButtonElement>();
onMounted(() => cancel.value?.focus());
const removing = computed(() =>
  Object.entries(affected).filter(([k]) => props.impact.counts[k]),
);
</script>
<template>
  <section role="alertdialog" aria-label="核对回收范围" class="dialog stack">
    <h2 class="row danger">
      <AlertTriangle />回收{{ labels[kind] }}「{{ title }}」？
    </h2>
    <strong v-if="kind === 'items'"
      >回收此 Item 将一并回收同一 Package 内所有接收机的数据。</strong
    >
    <strong v-if="impact.counts.packages"
      >存在采集数据。原始文件和复测关系会保留，覆盖进度将重新计算。</strong
    >
    <div class="tokens">
      <span v-for="[k, unit] in removing" :key="k"
        >{{ impact.counts[k] }} {{ unit }}</span
      >
    </div>
    <p v-if="impact.counts.updated_datasets">
      另外有
      {{ impact.counts.updated_datasets }} 份数据集草稿需要重新核对来源。
    </p>
    <p class="danger" v-if="impact.blocked">{{ impact.blocked }}</p>
    <template v-else>
      <p>
        独占 {{ bytesText(impact.exclusive_bytes) }} · 共享
        {{ impact.shared_files }} 个文件。移入后保留 30 天，到期需人工清理。
      </p>
      <p v-if="impact.counts.queues">
        关联队列将一同回收。恢复后请重新核对站次与计划。
      </p>
      <label
        >回收原因<input
          maxlength="160"
          v-model.trim="reason"
          placeholder="例如重复采集"
      /></label>
    </template>
    <div class="row">
      <button class="outline safe-cancel" ref="cancel" @click="emit('close')">
        取消</button
      ><span class="grow" /><button
        :disabled="busy || !!impact.blocked || !reason"
        class="primary destructive"
        @click="emit('confirm')"
      >
        确认回收
      </button>
    </div>
  </section>
</template>
<style scoped>
.tokens {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.tokens span {
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--soft);
  font-size: 12px;
}
.danger {
  color: var(--bad);
  overflow-wrap: anywhere;
}
</style>
