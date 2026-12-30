<script setup lang="ts">
import { computed } from "vue";
import {
  ChevronRight,
  Shield,
  Pencil,
  Trash2,
  ArrowUpRight,
  Radio,
} from "lucide-vue-next";
import {
  type CatalogMode,
  type CatalogRow,
  levels,
  statuses,
  titleFor,
} from "./catalog";

const props = defineProps<{
  loadedKind: CatalogMode;
  row: CatalogRow;
  located: boolean;
  full?: boolean;
  busy: boolean;
}>();
const emit = defineEmits<{
  jump: [kind: CatalogMode, row: CatalogRow];
  open: [row: CatalogRow];
  edit: [row: CatalogRow];
  protect: [row: CatalogRow];
  recycle: [row: CatalogRow];
  play: [row: CatalogRow];
}>();
const rowIndex = computed(() => levels.indexOf(props.loadedKind));
const rowNotes = computed(() => rowIndex.value > 2);
function info(kind: CatalogMode, row: CatalogRow) {
  switch (kind) {
    case "projects":
      return [
        row.place,
        row.owner,
        row.archived ? "已归档" : "",
        row.description,
      ]
        .filter(Boolean)
        .join(" · ");
    case "jobs":
      return [
        row.project_name,
        "场景 V" + row.scene_revision,
        row.layout_locked ? "点位已锁定" : "布点中",
      ].join(" · ");
    case "tasks":
      if (!row.radio)
        return [row.job_name, row.tx_code, "无射频配置"].join(" · ");
      if (row.signal_kind === "iq")
        return [
          row.job_name,
          row.radio.source === "listen" ? "IQ 监听" : "IQ 定时收发",
          Number(row.radio.center_hz) / 1e6 + " MHz",
          row.active_plan_version_id ? "已发布" : "草稿",
        ].join(" · ");
      return [
        row.job_name,
        "BS " + row.tx_code,
        row.radio.direction === "BOTH"
          ? "双向"
          : row.radio.direction === "UL"
            ? "上行"
            : "下行",
        "CH " + row.radio.channel,
        row.radio.phy,
        row.radio.period_us / 1000 + " ms",
        row.active_plan_version_id ? "已发布" : "草稿",
      ].join(" · ");
    default:
      return [
        row.job_name,
        row.task_name || row.tx_code,
        row.direction === "UL" ? "上行 · UE " + row.leg?.slice(3) : "下行",
        "计划 V" + row.plan_revision,
        "第 " + row.ordinal + " 站",
        new Date(row.triggered_at).toLocaleString("zh-CN", { hour12: false }),
      ].join(" · ");
  }
}
</script>
<template>
  <article class="record" :aria-current="located ? 'true' : undefined">
    <div class="summary">
      <strong :title="row.id">{{ titleFor(loadedKind, row) }}</strong>
      <span v-if="located" class="badge">已定位</span>
      <span v-if="rowNotes" class="badge" :class="row.status">{{
        statuses[row.status] || row.status
      }}</span>
      <p>{{ info(loadedKind, row) }}</p>
      <p v-if="row.protected" class="memo">已保护 · {{ row.protected }}</p>
      <p v-if="row.note" class="memo">{{ row.note }}</p>
    </div>
    <div class="numbers">
      <template v-if="!rowNotes">
        <button v-if="!rowIndex" @click="emit('jump', 'jobs', row)">
          {{ row.job_count }} Job
        </button>
        <button v-if="rowIndex < 2" @click="emit('jump', 'tasks', row)">
          {{ row.task_count }} Task
        </button>
        <button @click="emit('jump', 'packages', row)">
          {{ row.package_count }} Package
        </button>
        <button @click="emit('jump', 'items', row)">
          {{ row.item_count }} Item
        </button>
      </template>
      <template v-else-if="loadedKind === 'packages'">
        <small>有效 {{ row.matched }} / 目标 {{ row.target_count }}</small>
        <button @click="emit('jump', 'items', row)">
          查看 Item <ChevronRight />
        </button>
      </template>
      <template v-else
        ><small
          >实收 {{ row.record_count }} · 有效 {{ row.valid_count ?? "—" }} ·
          未配对 {{ row.unmatched_count ?? "—" }}</small
        ></template
      >
    </div>
    <div class="actions">
      <button
        v-if="rowNotes && row.status !== 'collecting'"
        class="link"
        @click="emit('play', row)"
        :disabled="busy"
      >
        <Radio />回放
      </button>
      <button
        class="link"
        @click="emit('open', row)"
        :disabled="busy || !!row.archived"
      >
        <ArrowUpRight />{{ rowNotes ? "到站" : "打开" }}
      </button>
      <button @click="emit('edit', row)" :disabled="busy || !!row.archived">
        <Pencil />{{ rowNotes ? "备注" : "编辑" }}
      </button>
      <button v-if="full" @click="emit('protect', row)" :disabled="busy">
        <Shield />{{ row.protected ? "解除保护" : "保护" }}
      </button>
      <button class="danger" @click="emit('recycle', row)" :disabled="busy">
        <Trash2 />回收
      </button>
    </div>
  </article>
</template>
<style scoped>
.numbers,
.actions {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.record {
  display: grid;
  align-items: center;
  grid-template-columns: minmax(0, 1fr) minmax(160px, 230px) auto;
  gap: 12px;
  padding: 18px 24px;
  border-bottom: 1px solid var(--line);
}
.record:hover {
  background: var(--soft);
}
.record[aria-current="true"] {
  background: var(--shade);
  box-shadow: inset 3px 0 0 var(--accent);
}
.record button {
  padding: 6px 7px;
  gap: 4px;
  font-size: 13px;
}
.summary {
  overflow-wrap: anywhere;
}
.summary p {
  font-size: 13px;
  margin-top: 4px;
}
.summary strong {
  font-size: 15px;
}
.badge {
  padding: 3px 8px;
  border-radius: 6px;
  background: var(--soft);
  font-size: 12px;
}
.badge {
  margin-left: 8px;
}
.accepted {
  background: var(--success-bg);
  color: var(--success);
}
.pending_review {
  background: var(--warn-bg);
  color: var(--warm);
}
.rejected,
.incomplete,
.interrupted,
.failed {
  background: var(--bad-bg);
  color: var(--bad);
}
.memo {
  white-space: pre-wrap;
}
.numbers button {
  background: var(--soft);
  color: var(--accent);
}
.actions {
  justify-content: flex-end;
}
.danger {
  color: var(--bad);
  overflow-wrap: anywhere;
}
button.danger:hover {
  background: var(--bad-bg);
}
@media (max-width: 840px) {
  .record {
    grid-template-columns: 1fr;
    gap: 7px;
  }
  .record {
    padding: 12px 16px;
  }
  .actions {
    justify-content: flex-start;
  }
  .record button {
    min-height: 36px;
  }
}
</style>
