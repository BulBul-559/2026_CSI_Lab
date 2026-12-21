<script setup lang="ts">
import { ref, onMounted } from "vue";
import { ArchiveRestore, Shield, Trash2 } from "lucide-vue-next";
import { api, action, busy, error } from "./api";
import {
  labels,
  bytesText,
  affected,
  type CatalogMode,
  type Impact,
  type CatalogRow,
} from "./catalog";
type Batch = {
  recycle_id: string;
  kind: CatalogMode;
  entity_id: string;
  version: number;
  display_name: string;
  reason: string;
  retained: number;
  eligible: boolean;
  expires_at: number;
  created_at: number;
  summary: Impact;
  origin: Partial<CatalogRow>;
};
const emit = defineEmits<{ changed: [] }>();
const list = ref<Batch[]>([]),
  offset = ref(0),
  total = ref(0),
  loaded = ref(false);
const active = ref<string>(),
  confirmation = ref(""),
  plan = ref<Impact>();
const date = (ms: number) =>
  new Date(ms).toLocaleString("zh-CN", { hour12: false });
function path(b: Batch) {
  return "recycle/" + b.recycle_id;
}
function summary(b: Batch) {
  const r = b.origin;
  return [
    r.project_name,
    r.job_name,
    r.task_name || r.tx_code,
    r.ordinal ? "第 " + r.ordinal + " 站" : "",
    r.location_code,
  ]
    .filter(Boolean)
    .join(" / ");
}
function range(p: Impact) {
  return Object.entries(affected)
    .filter(([k]) => p.counts[k])
    .map(([k, label]) => p.counts[k] + " " + label)
    .join(" · ");
}
async function load(start = 0): Promise<void> {
  active.value = undefined;
  confirmation.value = "";
  try {
    const res = await api("recycle?offset=" + start);
    if (!res.items.length && start > 0)
      return await load(Math.max(0, start - 40));
    total.value = res.total;
    list.value = res.items;
    offset.value = start;
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    loaded.value = true;
  }
}
function update(b: Batch, op: "restore" | "retain" | "purge") {
  action(async () => {
    const body =
      op === "purge"
        ? { token: plan.value!.token, confirm: confirmation.value }
        : op === "retain"
          ? { retained: !b.retained }
          : {};
    await api(path(b) + "/" + op, body, "POST", b.version);
    await load(offset.value);
    emit("changed");
  });
}
function inspect(b: Batch) {
  action(async () => {
    confirmation.value = "";
    plan.value = await api(path(b) + "/impact");
    active.value = b.recycle_id;
  });
}
onMounted(() => load());
</script>
<template>
  <section class="bin">
    <div class="row">
      <h2>回收站 · {{ total }}</h2>
      <span class="grow" /><button class="outline" @click="load(offset)">
        刷新
      </button>
    </div>
    <p>
      原始数据和关联关系仍保存在 PC-A。默认保留 30
      天，期限届满后可手动清理。恢复整批记录会重新计算覆盖进度。
    </p>
    <p v-if="loaded && !total" class="empty">回收站为空</p>
    <article v-for="b in list" :key="b.recycle_id">
      <div class="row">
        <b>{{ labels[b.kind] }} · {{ summary(b) }}</b
        ><span class="grow" /><strong>{{
          b.retained
            ? "长期保留"
            : b.eligible
              ? "可清理"
              : "保留至 " + date(b.expires_at)
        }}</strong>
      </div>
      <p>{{ b.display_name }} · {{ date(b.created_at) }}　{{ b.reason }}</p>
      <p>
        {{ range(b.summary) }}　独占约
        {{ bytesText(b.summary.exclusive_bytes) }} ·
        {{ b.summary.shared_files }} 个共享文件
      </p>
      <small>来源 {{ b.entity_id }} · 批次 {{ b.recycle_id }}</small>
      <div class="row actions">
        <button class="outline" :disabled="busy" @click="update(b, 'restore')">
          <ArchiveRestore />恢复整批
        </button>
        <button :disabled="busy" @click="update(b, 'retain')">
          <Shield />{{ b.retained ? "取消长期保留" : "长期保留" }}
        </button>
        <button
          class="danger"
          v-if="b.eligible"
          :disabled="busy"
          @click="inspect(b)"
        >
          <Trash2 />清理预检
        </button>
      </div>
      <div v-if="active === b.recycle_id && plan" class="confirm">
        <strong v-if="plan.blocked">{{ plan.blocked }}</strong>
        <template v-else>
          <p>
            将永久清除 {{ range(plan) }}，预计可释放
            {{
              bytesText(plan.exclusive_bytes)
            }}。共享文件不清除。此操作不可恢复。
          </p>
          <label>输入“永久清除”确认 <input v-model="confirmation" /></label>
          <button
            class="danger"
            :disabled="busy || confirmation !== '永久清除'"
            @click="update(b, 'purge')"
          >
            确认永久清除
          </button>
        </template>
        <button @click="active = undefined">取消</button>
      </div>
    </article>
    <div class="row" v-if="total > 40">
      <button :disabled="!offset" @click="load(offset - 40)">上一页</button
      >{{ offset / 40 + 1 }} / {{ Math.ceil(total / 40)
      }}<button :disabled="offset + 40 >= total" @click="load(offset + 40)">
        下一页
      </button>
    </div>
  </section>
</template>
<style scoped>
.bin {
  overflow: auto;
  flex: 1;
  background: var(--page);
  padding: clamp(12px, 3vw, 42px) max(12px, calc(50vw - 610px));
  overflow-wrap: anywhere;
}
.row {
  flex-wrap: wrap;
}
article {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  margin: 14px 0;
  padding: 16px;
}
p,
small {
  color: var(--muted);
}
p {
  margin: 7px 0;
}
strong {
  color: var(--accent);
}
.confirm {
  background: var(--bad-bg);
  padding: 14px;
  border-radius: 8px;
}
.confirm strong,
.danger {
  color: var(--bad);
}
.actions {
  margin: 12px 0 0;
}
</style>
