<script setup lang="ts">
import { ref, computed, watch, onMounted, onUnmounted, nextTick } from "vue";
import {
  ChevronRight,
  Maximize2,
  Shield,
  X,
  Search,
  Pencil,
  Trash2,
  ArrowUpRight,
  ListTree,
  Radio,
  AlertTriangle,
  ChevronLeft,
} from "lucide-vue-next";
import { api, action, busy, error, type Project, type Scene } from "./api";
import {
  type CatalogMode,
  type CatalogRow,
  type Impact,
  labels,
  levels,
  titleFor,
  affected,
  statuses,
  bytesText,
} from "./catalog";
import { sealedCounts, type SealedCounts } from "./captureCounts";
import type { Job } from "./planning";
import Waves from "./Waves.vue";
import PacketSummary from "./PacketSummary.vue";
import RecycleBin from "./RecycleBin.vue";
import CatalogExplorer from "./CatalogExplorer.vue";
const props = defineProps<{
  expanded?: boolean;
  initial: CatalogMode;
  project?: Project;
  scene?: Scene;
  job?: Job;
  refresh: () => Promise<void>;
}>();
const emit = defineEmits<{ close: []; open: [row: CatalogRow] }>();
const full = ref(props.expanded);
const sections = ["层级", "表格", "空间", "回收站"] as const;
const section = ref<(typeof sections)[number]>("层级");
const reason = ref("");
const explorer = ref<InstanceType<typeof CatalogExplorer>>();
const context = ref<Record<string, string>>();
const located = ref("");
function layerScope() {
  const f: Record<string, string> = { q: q.value, status: status.value };
  for (const p of parents.value) f[p.level.slice(0, -1) + "_id"] = p.id!;
  if (scope.value.scene_version_id && index.value > 0)
    f.scene_version_id = scope.value.scene_version_id;
  return f;
}
let lastScope = "";
function navigate(name: (typeof sections)[number]) {
  if (section.value === "层级" && name !== "层级") {
    const f = layerScope();
    const signature = JSON.stringify(f);
    if (signature !== lastScope) {
      lastScope = signature;
      context.value = f;
    }
  }
  if ((name === "表格" || name === "空间") && !context.value)
    context.value = layerScope();
  section.value = name;
}
function locate(row: CatalogRow) {
  section.value = "层级";
  jump("items", row);
  located.value = row.id;
  // Inspecting one Item must not implicitly narrow the search to its Package.
  lastScope = JSON.stringify(layerScope());
}
const kind = ref(props.initial);
const scope = ref<Partial<CatalogRow>>({
  ...(props.project
    ? {
        project_id: props.project.project_id,
        project_name: props.project.name,
        scene_version_id: props.scene?.scene_version_id,
      }
    : {}),
  ...(kind.value === "tasks" && props.job
    ? { job_id: props.job.job_id, job_name: props.job.name }
    : {}),
});
const parents = computed(() =>
  [
    {
      level: "projects" as const,
      id: scope.value.project_id,
      name: scope.value.project_name,
    },
    {
      level: "jobs" as const,
      id: scope.value.job_id,
      name: scope.value.job_name,
    },
    {
      level: "tasks" as const,
      id: scope.value.task_id,
      name: scope.value.task_name || scope.value.tx_code,
    },
    {
      level: "packages" as const,
      id: scope.value.package_id,
      name: scope.value.package_id?.slice(-8),
    },
  ].filter((p, i) => p.id && i < index.value),
);
const index = computed(() => levels.indexOf(kind.value));
// Leave the previous page inert until the matching rows and renderer can swap together.
const loadedKind = ref(kind.value);
const rowIndex = computed(() => levels.indexOf(loadedKind.value));
const rowNotes = computed(() => rowIndex.value > 2);
const list = ref<CatalogRow[]>([]);
const loading = ref(false),
  q = ref(""),
  status = ref(""),
  total = ref(0),
  offset = ref(0);
const limit = 30;
const focus = ref<HTMLButtonElement>(),
  pane = ref<HTMLElement>();
const modal = ref<"edit" | "delete" | "preview" | "protect">();
const current = ref<CatalogRow>();
const form = ref({ name: "", place: "", owner: "", description: "", note: "" });
const impact = ref<Impact>(),
  preview = ref<SealedCounts>();
const removing = computed(() =>
  Object.entries(affected).filter(([k]) => impact.value?.counts[k]),
);
const title = (r: CatalogRow) => titleFor(loadedKind.value, r);
const noteMode = computed(() => index.value > 2);
const path = (r: CatalogRow) => "manage/" + kind.value + "/" + r.id;
let serial = 0;
async function load() {
  const request = ++serial,
    requestedKind = kind.value;
  loading.value = true;
  const search = new URLSearchParams({
    q: q.value.trim(),
    limit: String(limit),
    offset: String(offset.value),
  });
  for (const p of parents.value)
    search.set(p.level.slice(0, -1) + "_id", p.id!);
  if (scope.value.scene_version_id && index.value > 0)
    search.set("scene_version_id", scope.value.scene_version_id);
  if (noteMode.value && status.value) search.set("status", status.value);
  try {
    const result = await api<{ total: number; items: CatalogRow[] }>(
      "manage/" + kind.value + "?" + search,
    );
    if (request !== serial) return;
    loadedKind.value = requestedKind;
    list.value = result.items;
    total.value = result.total;
    if (!list.value.length && total.value && offset.value) {
      offset.value = 0;
      return;
    }
    if (pane.value) pane.value.scrollTop = 0;
    if (located.value) {
      await nextTick();
      pane.value
        ?.querySelector('[aria-current="true"]')
        ?.scrollIntoView({ block: "nearest" });
    }
  } catch (e) {
    if (request === serial) {
      list.value = [];
      total.value = 0;
      error.value = (e as Error).message;
    }
  } finally {
    if (request === serial) loading.value = false;
  }
}
let debounce: number;
watch([q, status, kind, scope], () => {
  offset.value = 0;
});
watch([kind, scope, q, status, offset], () => {
  clearTimeout(debounce);
  serial++;
  loading.value = true;
  debounce = window.setTimeout(load, q.value ? 180 : 0);
});
function jump(k: CatalogMode, r?: CatalogRow) {
  located.value = "";
  lastScope = "";
  if (r) scope.value = r;
  else {
    const next = { ...scope.value };
    const at = levels.indexOf(k);
    if (at < 4) delete next.package_id;
    if (at < 3) delete next.task_id;
    if (at < 2) delete next.job_id;
    if (!at) scope.value = {};
    else scope.value = next;
  }
  kind.value = k;
  q.value = "";
  status.value = "";
  offset.value = 0;
}
function close() {
  if (busy.value) return;
  if (modal.value) {
    modal.value = undefined;
    focus.value?.focus();
  } else emit("close");
}
function escape(e: KeyboardEvent) {
  if (e.key === "Escape") close();
}
onMounted(() => {
  window.addEventListener("keydown", escape);
  focus.value?.focus();
  void load();
});
onUnmounted(() => {
  window.removeEventListener("keydown", escape);
  clearTimeout(debounce);
  serial++;
});
function openEditor(r: CatalogRow) {
  current.value = r;
  form.value = {
    name: r.name || "",
    place: r.place || "",
    owner: r.owner || "",
    description: r.description || "",
    note: r.note || "",
  };
  modal.value = "edit";
}
async function reload(fromExplorer = false) {
  modal.value = undefined;
  await props.refresh();
  await Promise.all([
    load(),
    fromExplorer ? undefined : explorer.value?.refresh(),
  ]);
}
function save() {
  action(async () => {
    const row = current.value!;
    const data = form.value;
    await api(
      kind.value === "projects" ? "projects/" + row.id : path(row),
      kind.value === "projects"
        ? data
        : noteMode.value
          ? { note: data.note }
          : { name: data.name },
      "PATCH",
      row.version,
    );
    await reload();
  });
}
function protect(r: CatalogRow) {
  current.value = r;
  reason.value = r.protected || "";
  modal.value = "protect";
}
function saveProtection() {
  action(async () => {
    const row = current.value!;
    await api(
      path(row) + "/protection",
      { reason: row.protected ? "" : reason.value },
      "POST",
      row.version,
    );
    modal.value = undefined;
    await Promise.all([load(), explorer.value?.refresh()]);
  });
}
function confirmDelete(r: CatalogRow) {
  reason.value = "";
  action(async () => {
    impact.value = await api<Impact>(path(r) + "/impact");
    current.value = r;
    modal.value = "delete";
    await nextTick();
    document.querySelector<HTMLElement>(".safe-cancel")?.focus();
  });
}
function remove() {
  action(async () => {
    const row = current.value!;
    const token = impact.value!.token;
    try {
      await api(
        path(row) + "/recycle",
        { token, reason: reason.value },
        "POST",
        impact.value!.version,
      );
    } catch (e) {
      modal.value = undefined;
      await load();
      throw e;
    }
    // Removing an item also removes its paired Package.
    if (scope.value.package_id === row.package_id && row.package_id)
      jump("packages");
    await reload();
  });
}
function play(row: CatalogRow) {
  action(async () => {
    const g = await api("packages/" + row.package_id);
    preview.value = sealedCounts(g);
    current.value = row;
    modal.value = "preview";
  });
}
function info(r: CatalogRow) {
  switch (loadedKind.value) {
    case "projects":
      return [r.place, r.owner, r.archived ? "已归档" : "", r.description]
        .filter(Boolean)
        .join(" · ");
    case "jobs":
      return [
        r.project_name,
        "场景 V" + r.scene_revision,
        r.layout_locked ? "点位已锁定" : "布点中",
      ].join(" · ");
    case "tasks":
      if (!r.radio) return [r.job_name, r.tx_code, "无射频配置"].join(" · ");
      return [
        r.job_name,
        "BS " + r.tx_code,
        r.radio.direction === "BOTH"
          ? "双向"
          : r.radio.direction === "UL"
            ? "上行"
            : "下行",
        "CH " + r.radio.channel,
        r.radio.phy,
        r.radio.period_us / 1000 + " ms",
        r.active_plan_version_id ? "已发布" : "草稿",
      ].join(" · ");
    default:
      return [
        r.job_name,
        r.task_name || r.tx_code,
        r.direction === "UL" ? "上行 · UE " + r.leg?.slice(3) : "下行",
        "计划 V" + r.plan_revision,
        "第 " + r.ordinal + " 站",
        new Date(r.triggered_at).toLocaleString("zh-CN", { hour12: false }),
      ].join(" · ");
  }
}
</script>
<template>
  <div class="overlay drawer-shade" @click.self="close">
    <aside
      class="drawer"
      :class="{ full }"
      role="dialog"
      aria-modal="true"
      aria-label="数据管理"
      :inert="!!modal"
    >
      <div class="row top">
        <ListTree />
        <h2>{{ full ? "数据中心" : "数据管理" }}</h2>
        <button v-if="!full" @click="full = true"><Maximize2 />完整页面</button>
        <div class="row sections" v-else>
          <button
            v-for="name in sections"
            :key="name"
            :aria-pressed="section === name"
            @click="navigate(name)"
          >
            {{ name }}
          </button>
        </div>
        <span class="grow" /><button
          aria-label="关闭管理"
          ref="focus"
          @click="close"
        >
          <X />
        </button>
      </div>
      <RecycleBin v-if="section === '回收站'" @changed="reload()" />
      <CatalogExplorer
        v-if="full && context"
        v-show="section === '表格' || section === '空间'"
        ref="explorer"
        :filters="context"
        :spatial="section === '空间'"
        @switch="navigate"
        @locate="locate"
        @play="play"
        @changed="reload(true)"
      />
      <template v-if="section === '层级'">
        <div class="tabs">
          <button
            v-for="k in levels"
            :key="k"
            :class="{ on: k === kind }"
            :aria-pressed="k === kind"
            @click="jump(k)"
          >
            {{ labels[k] }}
          </button>
        </div>
        <div class="row filters">
          <div class="crumbs" v-if="parents.length">
            <button
              class="link"
              v-for="p in parents"
              :key="p.id"
              @click="jump(p.level)"
            >
              <span :title="p.name">{{ p.name }}</span><ChevronRight />
            </button>
          </div>
          <b>{{ labels[kind] }} · {{ loadedKind === kind ? total : "…" }}</b
          ><span class="grow" />
          <select v-if="noteMode" aria-label="审核状态" v-model="status">
            <option value="">全部状态</option>
            <option v-for="(s, k) in statuses" :key="k" :value="k">
              {{ s }}
            </option>
          </select>
          <label class="search"
            ><Search /><input
              type="search"
              aria-label="搜索记录"
              placeholder="搜索名称、点号或 ID"
              v-model="q"
          /></label>
        </div>
        <div ref="pane" class="rows" :aria-busy="loading">
          <p v-if="!list.length" class="empty">
            {{
              loading
                ? "正在读取…"
                : q || status
                  ? "没有匹配的记录"
                  : "暂无" + labels[kind] + " 记录"
            }}
          </p>
          <article
            v-for="r in list"
            :key="loadedKind + r.id"
            class="record"
            :aria-current="
              loadedKind === 'items' && located === r.id ? 'true' : undefined
            "
            :inert="loading"
          >
            <div class="summary">
              <strong :title="r.id">{{ title(r) }}</strong>
              <span
                v-if="loadedKind === 'items' && located === r.id"
                class="badge"
                >已定位</span
              >
              <span v-if="rowNotes" class="badge" :class="r.status">{{
                statuses[r.status] || r.status
              }}</span>
              <p>{{ info(r) }}</p>
              <p v-if="r.protected" class="memo">已保护 · {{ r.protected }}</p>
              <p v-if="r.note" class="memo">{{ r.note }}</p>
            </div>
            <div class="numbers">
              <template v-if="!rowNotes">
                <button v-if="!rowIndex" @click="jump('jobs', r)">
                  {{ r.job_count }} Job
                </button>
                <button v-if="rowIndex < 2" @click="jump('tasks', r)">
                  {{ r.task_count }} Task
                </button>
                <button @click="jump('packages', r)">
                  {{ r.package_count }} Package
                </button>
                <button @click="jump('items', r)">
                  {{ r.item_count }} Item
                </button>
              </template>
              <template v-else-if="loadedKind === 'packages'">
                <small>有效 {{ r.matched }} / 目标 {{ r.target_count }}</small>
                <button @click="jump('items', r)">
                  查看 Item <ChevronRight />
                </button>
              </template>
              <template v-else
                ><small
                  >实收 {{ r.record_count }} · 有效 {{ r.valid_count ?? "—" }} ·
                  未配对 {{ r.unmatched_count ?? "—" }}</small
                ></template
              >
            </div>
            <div class="actions">
              <button
                v-if="rowNotes && r.status !== 'collecting'"
                class="link"
                @click="play(r)"
                :disabled="busy"
              >
                <Radio />回放
              </button>
              <button
                class="link"
                @click="emit('open', r)"
                :disabled="busy || !!r.archived"
              >
                <ArrowUpRight />{{ rowNotes ? "到站" : "打开" }}
              </button>
              <button @click="openEditor(r)" :disabled="busy || !!r.archived">
                <Pencil />{{ rowNotes ? "备注" : "编辑" }}
              </button>
              <button v-if="full" @click="protect(r)" :disabled="busy">
                <Shield />{{ r.protected ? "解除保护" : "保护" }}
              </button>
              <button class="danger" @click="confirmDelete(r)" :disabled="busy">
                <Trash2 />回收
              </button>
            </div>
          </article>
        </div>
        <div class="row foot">
          <small>{{
            noteMode
              ? "复采保留独立记录。同一 Package 内的接收数据整组管理。"
              : "点击数量可继续查看下一级记录。"
          }}</small><span class="grow" />
          <button
            aria-label="上一页"
            class="outline"
            :disabled="!offset"
            @click="offset -= limit"
          >
            <ChevronLeft />
          </button>
          <span
            >{{ 1 + offset / limit }} /
            {{ Math.max(1, Math.ceil(total / limit)) }}</span
          >
          <button
            aria-label="下一页"
            class="outline"
            :disabled="offset + limit >= total"
            @click="offset += limit"
          >
            <ChevronRight />
          </button>
        </div>
      </template>
    </aside>
    <div v-if="modal && current" class="overlay" @click.self="close">
      <form
        v-if="modal === 'edit'"
        role="dialog"
        aria-label="修改记录"
        class="dialog stack"
        @submit.prevent="save"
      >
        <h2>{{ noteMode ? "编辑备注" : "编辑" + labels[kind] }}</h2>
        <label v-if="!noteMode"
          >{{ labels[kind] }}名称<input
            v-model.trim="form.name"
            required
            maxlength="160"
        /></label>
        <template v-if="kind === 'projects'">
          <label
            >地点<input v-model.trim="form.place" required maxlength="160"
          /></label>
          <label
            >负责人<input v-model.trim="form.owner" required maxlength="160"
          /></label>
          <label>项目说明<textarea v-model="form.description" /></label>
        </template>
        <label v-if="noteMode || !index"
          >备注<textarea maxlength="4000" v-model="form.note" rows="3" />
        </label>
        <small v-if="kind === 'tasks'"
          >可在采集计划中修改任务参数和站次。</small
        >
        <div class="row">
          <button type="button" @click="close">取消</button
          ><span class="grow" /><button
            class="primary"
            :disabled="busy || (!noteMode && !form.name)"
          >
            保存修改
          </button>
        </div>
      </form>
      <form
        v-if="modal === 'protect'"
        class="dialog stack"
        role="dialog"
        aria-label="记录保护"
        @submit.prevent="saveProtection"
      >
        <h2>
          {{ current.protected ? "解除保护" : "保护记录" }} ·
          {{ title(current) }}
        </h2>
        <p>
          保护范围包括全部子记录。Item 按整组 Package
          保护。已发布版本的依赖始终受保护。
        </p>
        <label
          >保护原因<input
            v-model.trim="reason"
            :disabled="!!current.protected"
            maxlength="160"
            required
        /></label>
        <div class="row">
          <button type="button" class="outline" @click="close">取消</button
          ><button class="primary" :disabled="busy || !reason">
            {{ current.protected ? "确认解除" : "确认保护" }}
          </button>
        </div>
      </form>
      <section
        v-if="modal === 'delete' && impact"
        role="alertdialog"
        aria-label="核对回收范围"
        class="dialog stack"
      >
        <h2 class="row danger">
          <AlertTriangle />回收{{ labels[kind] }}「{{ title(current) }}」？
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
          <button class="outline safe-cancel" @click="close">取消</button
          ><span class="grow" /><button
            :disabled="busy || !!impact.blocked || !reason"
            class="primary destructive"
            @click="remove"
          >
            确认回收
          </button>
        </div>
      </section>
      <section
        v-if="modal === 'preview' && preview"
        class="dialog stack replay"
        role="dialog"
        aria-label="查看实采数据"
      >
        <div class="row">
          <h2>
            {{
              section === "层级" ? title(current) : titleFor("items", current)
            }}
            · 同包回放
          </h2>
          <span class="grow" /><button aria-label="关闭回放" @click="close">
            <X />
          </button>
        </div>
        <PacketSummary :stats="preview" />
        <Waves
          v-if="preview.replay"
          :path="'packages/' + current.package_id"
          :total="preview.replay"
          :unit="preview.paired ? '对' : '包'"
          :incomplete="current.status === 'incomplete'"
        />
        <p v-else>没有可回放的有效事件。</p>
      </section>
    </div>
  </div>
</template>
<style scoped>
.drawer.full {
  width: 100vw;
}
.sections {
  flex-wrap: wrap;
  gap: 3px;
}
.sections button[aria-pressed="true"] {
  color: var(--on-action);
  background: var(--nav-highlight);
  border-color: var(--nav-line);
}
@media (max-width: 600px) {
  .top .sections {
    order: 3;
    width: 100%;
    justify-content: space-between;
  }
  .sections button {
    padding-inline: 9px;
  }
}

.drawer-shade {
  z-index: 7;
  justify-items: end;
}
:global(body:has(.drawer-shade)) {
  overflow: hidden;
}
.drawer {
  width: min(1020px, 100vw);
  height: 100dvh;
  display: flex;
  flex-direction: column;
  background: var(--panel);
  box-shadow: -12px 0 60px #0b203526;
  overflow: hidden;
}
.top,
.tabs,
.filters,
.foot {
  padding: 14px 24px;
  flex-wrap: wrap;
}
.top {
  background: var(--nav);
  color: var(--nav-ink);
}
.top button:hover {
  background: var(--nav-highlight);
  color: var(--nav-ink);
}
.top button:focus-visible {
  outline-color: var(--nav-mark);
}
.tabs {
  display: flex;
  gap: 4px;
  border-bottom: 1px solid var(--line);
  padding-block: 10px;
}
.filters {
  background: var(--soft);
  border-bottom: 1px solid var(--line);
}
.filters select {
  width: auto;
}
.crumbs,
.numbers,
.actions,
.tokens {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 5px;
}
.crumbs button {
  max-width: min(240px, 60vw);
  overflow: hidden;
  white-space: nowrap;
  justify-content: start;
}
.crumbs button span {
  overflow: hidden;
  text-overflow: ellipsis;
}
.search {
  position: relative;
  min-width: 170px;
}
.search svg {
  width: 16px;
  position: absolute;
  left: 10px;
  top: 7px;
  color: var(--muted);
}
.search input {
  padding-left: 34px;
}
.rows {
  flex: 1;
  overflow-y: auto;
  overscroll-behavior: contain;
}
.rows[aria-busy="true"] {
  opacity: 0.6;
  pointer-events: none;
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
.badge,
.tokens span {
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
.foot {
  border-top: 1px solid var(--line);
}
.replay {
  width: min(94vw, 1320px);
  grid-template-columns: minmax(0, 1fr);
}
.replay > .row {
  position: sticky;
  top: -26px;
  z-index: 1;
  background: var(--panel);
  padding-block: 8px;
}
@media (max-width: 840px) {
  .record {
    grid-template-columns: 1fr;
    gap: 7px;
  }
  .top,
  .tabs,
  .filters,
  .foot,
  .record {
    padding: 12px 16px;
  }
  .actions {
    justify-content: flex-start;
  }
  .search {
    flex: 1;
  }
  .tabs button {
    padding: 6px;
  }
  .foot small {
    display: none;
  }
  .record button {
    min-height: 36px;
  }
  .tabs {
    gap: 0;
  }
}
</style>
