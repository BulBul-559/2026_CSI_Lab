<script setup lang="ts">
import { ref, computed, onMounted, onUnmounted } from "vue";
import {
  ChevronRight,
  Maximize2,
  X,
  Search,
  ListTree,
  ChevronLeft,
} from "lucide-vue-next";
import {
  api,
  action,
  busy,
  iqSupported,
  type Project,
  type Scene,
} from "./api";
import {
  type CatalogMode,
  type CatalogRow,
  type Impact,
  labels,
  levels,
  titleFor,
  statuses,
} from "./catalog";
import { sealedCounts, type SealedCounts } from "./captureCounts";
import type { Job } from "./planning";
import Waves from "./Waves.vue";
import PacketSummary from "./PacketSummary.vue";
import CatalogRecord from "./CatalogRecord.vue";
import RecycleImpact from "./RecycleImpact.vue";
import { useCatalogListing } from "./useCatalogListing";
import RecycleBin from "./RecycleBin.vue";
import CatalogExplorer from "./CatalogExplorer.vue";
import IQRecords from "./IQRecords.vue";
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
const sections = ["层级", "表格", "空间", "IQ", "回收站"] as const;
const visibleSections = computed(() =>
  sections.filter((name) => name !== "IQ" || iqSupported.value),
);
const section = ref<(typeof sections)[number]>("层级");
const reason = ref("");
const explorer = ref<InstanceType<typeof CatalogExplorer>>();
const context = ref<Record<string, string>>();
const {
  kind,
  scope,
  parents,
  index,
  noteMode,
  loadedKind,
  list,
  loading,
  q,
  status,
  total,
  offset,
  limit,
  pane,
  located,
  layerScope,
  jump: jumpTo,
  load,
} = useCatalogListing(props);
let lastScope = "";
function jump(kind: CatalogMode, row?: CatalogRow) {
  lastScope = "";
  jumpTo(kind, row);
}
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
const focus = ref<HTMLButtonElement>();
const modal = ref<"edit" | "delete" | "preview" | "protect">();
const current = ref<CatalogRow>();
const form = ref({ name: "", place: "", owner: "", description: "", note: "" });
const impact = ref<Impact>(),
  preview = ref<SealedCounts>();
const title = (r: CatalogRow) => titleFor(loadedKind.value, r);
const path = (r: CatalogRow) => "manage/" + kind.value + "/" + r.id;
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
            v-for="name in visibleSections"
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
      <IQRecords v-if="iqSupported && section === 'IQ'" :scope="context" />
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
          <CatalogRecord
            v-for="r in list"
            :key="loadedKind + r.id"
            :loaded-kind="loadedKind"
            :row="r"
            :located="loadedKind === 'items' && located === r.id"
            :full="full"
            :busy="busy"
            :inert="loading"
            @jump="jump"
            @open="emit('open', $event)"
            @edit="openEditor"
            @play="play"
            @protect="protect"
            @recycle="confirmDelete"
          />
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
      <RecycleImpact
        v-if="modal === 'delete' && impact"
        :kind="kind"
        :title="title(current)"
        :impact="impact"
        :busy="busy"
        v-model:reason="reason"
        @confirm="remove"
        @close="close"
      />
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
    padding-inline: clamp(4px, 1.8vw, 9px);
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
.crumbs {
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
  .top,
  .tabs,
  .filters,
  .foot {
    padding: 12px 16px;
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
  .tabs {
    gap: 0;
  }
}
</style>
