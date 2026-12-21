<script setup lang="ts">
import { computed, ref, watch, shallowRef } from "vue";
import {
  List,
  Trash2,
  Save,
  Pencil,
  LockKeyhole,
  ListOrdered,
  X,
} from "lucide-vue-next";
import { action, busy, type Site, type XYZ } from "./api";
import { pathLength, pointCode, spatialOrder, renumber } from "./pointOrder";
import type { PlannedSites } from "./usePlannedSites";

const props = defineProps<{ model: PlannedSites; locked?: boolean }>();
const m = props.model; // keyed by role in Room
const list = ref<HTMLDivElement>();
const pageSelected = computed(
  () => m.segment.filter((p) => m.checked.has(p)).length,
);
const protectedSelection = computed(() => m.marked.some((p) => p.locked));
const edit = ref<Site>();
const remove = shallowRef<Site[]>();
const numbering = ref(false);
const order = ref<"spatial" | "current">("spatial");
const prefix = ref(m.prefix),
  start = ref(1);
const validRange = computed(
  () =>
    prefix.value.trim() &&
    Number.isSafeInteger(start.value) &&
    start.value >= 0,
);
const route = computed(() => {
  if (!numbering.value) return [];
  const rows = m.entries.filter((p) => m.checked.has(p));
  return order.value === "spatial" ? spatialOrder(rows) : rows;
});

watch(
  () => m.page,
  () => {
    if (list.value) list.value.scrollTop = 0;
  },
  { flush: "post" },
);
watch(
  () => m.selected,
  (p) => {
    if (p)
      list.value
        ?.querySelector("button.on")
        ?.scrollIntoView({ block: "nearest" });
  },
  { flush: "post" },
);
function select(points: Site[], on: boolean) {
  for (const p of points) on ? m.checked.add(p) : m.checked.delete(p);
}
function beginEdit(site: Site) {
  edit.value = { ...site, xyz_m: [...site.xyz_m] as XYZ };
}
function beginNumbering() {
  action(async () => {
    if (m.marked.some((s) => !s.xyz_m.every(Number.isFinite)))
      throw Error("请先补齐点位坐标");
    start.value = 1;
    order.value = "spatial";
    numbering.value = true;
  });
}
function submit() {
  action(async () => {
    if (edit.value) {
      await m.edit(edit.value);
      edit.value = undefined;
    } else if (remove.value) {
      await m.remove(remove.value);
      remove.value = undefined;
    } else if (numbering.value) {
      const next = renumber(m.entries, route.value, prefix.value, start.value);
      if (m.tab === "draft") {
        const saved = new Set(m.saved.map((p) => p.code));
        const conflict = next.find((p) => saved.has(p.code));
        if (conflict)
          throw Error(conflict.code + " 与已保存的点重名，请改用其他编号");
      }
      await m.reorder(next);
      numbering.value = false;
    }
  });
}
function close() {
  if (busy.value) return;
  edit.value = undefined;
  remove.value = undefined;
  numbering.value = false;
}
const position = (p: XYZ) =>
  p.map((x) => (Number.isFinite(x) ? x.toFixed(2) : "—")).join(" / ");
const lockHint =
  "已用于计划的点位受保护。要修改这些点位，请新建 Job 并复制点位。";
</script>
<template>
  <aside class="panel records">
    <div class="row">
      <List />
      <h2>位置清单</h2>
      <span class="grow" /><span class="kind">{{ m.name }}点</span>
    </div>
    <div v-if="!locked" class="switch">
      <button :class="{ on: m.tab === 'saved' }" @click="m.switchTab('saved')">
        已保存 {{ m.saved.length }}
      </button>
      <button :class="{ on: m.tab === 'draft' }" @click="m.switchTab('draft')">
        预览 {{ m.draft.length }}
      </button>
    </div>
    <div class="bulk" v-if="!locked && m.entries.length">
      <div class="row">
        <label
          ><input
            type="checkbox"
            :disabled="!m.segment.length"
            :checked="m.segment.length > 0 && pageSelected === m.segment.length"
            :indeterminate="pageSelected > 0 && pageSelected < m.segment.length"
            @change="
              select(m.segment, ($event.target as HTMLInputElement).checked)
            "
          />全选当前页</label
        >
        <label title="包括所有分页和高度">
          <input
            type="checkbox"
            :checked="m.checked.size === m.entries.length"
            :indeterminate="
              m.checked.size > 0 && m.checked.size < m.entries.length
            "
            @change="
              select(m.entries, ($event.target as HTMLInputElement).checked)
            "
          />全选所有节点
        </label>
      </div>
      <div v-if="m.checked.size" class="selection">
        <div class="row">
          <b>已选 {{ m.checked.size }} / {{ m.entries.length }}</b>
          <span class="grow" /><button class="link" @click="m.checked.clear()">
            取消选择
          </button>
        </div>
        <small
          v-if="m.z !== '' && m.marked.some((p) => p.xyz_m[2] !== Number(m.z))"
          >含其他高度的点位</small
        >
        <div class="row">
          <button
            class="outline"
            :disabled="busy || protectedSelection"
            @click="beginNumbering"
          >
            <ListOrdered />重新编号
          </button>
          <button
            class="outline danger"
            :disabled="busy || protectedSelection"
            @click="remove = m.marked"
          >
            <Trash2 />删除所选
          </button>
        </div>
        <small v-if="protectedSelection">{{ lockHint }}</small>
      </div>
    </div>
    <div ref="list" class="siteList">
      <div v-if="!m.segment.length" class="muted">暂无点位</div>
      <div
        v-for="(p, i) in m.segment"
        :key="i"
        class="item"
        :class="{ marked: m.checked.has(p) }"
      >
        <input
          v-if="!locked"
          type="checkbox"
          :aria-label="'选择点位 ' + p.code"
          :checked="m.checked.has(p)"
          @change="select([p], ($event.target as HTMLInputElement).checked)"
        />
        <button
          :class="{ on: m.selected === p }"
          @click="m.focus(p)"
          :title="p.code + ' · ' + p.xyz_m.join(' / ')"
        >
          <LockKeyhole v-if="p.locked" aria-label="已用于计划" />
          <b>{{ p.code }}</b><small>{{ position(p.xyz_m) }}</small>
        </button>
      </div>
    </div>
    <div class="row pager" v-if="m.pageCount > 1">
      <button :disabled="!m.page" @click="m.page--">上一页</button>
      {{ m.page + 1 }} / {{ m.pageCount }}
      <button :disabled="m.page + 1 >= m.pageCount" @click="m.page++">
        下一页
      </button>
    </div>
    <template v-if="!locked && m.selected && !m.checked.size">
      <div class="row">
        <input
          v-if="m.tab === 'draft'"
          aria-label="点名"
          v-model="m.selected.code"
          maxlength="160"
        />
        <b v-else class="selectedCode" :title="m.selected.code">{{
          m.selected.code
        }}</b>
        <span class="grow" />
        <button
          v-if="m.tab === 'saved'"
          class="outline"
          :disabled="busy || m.selected.locked"
          @click="beginEdit(m.selected)"
        >
          <Pencil />修改
        </button>
        <button
          class="outline danger"
          :disabled="busy || m.selected.locked"
          :title="m.tab === 'draft' ? '移除预览点' : '删除已保存点'"
          @click="
            m.tab === 'draft' ? m.remove([m.selected]) : (remove = [m.selected])
          "
        >
          <Trash2 />
        </button>
      </div>
      <small v-if="m.selected.locked">{{ lockHint }}</small>
      <div class="trio" v-if="m.tab === 'draft'">
        <input
          v-for="(_, i) in m.selected.xyz_m"
          :key="i"
          type="number"
          step="any"
          :aria-label="'预览点' + 'XYZ'[i]"
          v-model.number="m.selected.xyz_m[i]"
        />
      </div>
    </template>
    <button
      class="primary"
      v-if="m.tab === 'draft' && m.draft.length"
      @click="action(m.save)"
      :disabled="busy"
    >
      <Save />保存 {{ m.draft.length }} 个 {{ m.name }}点
    </button>
    <div
      class="overlay"
      v-if="edit || remove || numbering"
      @keydown.esc="close"
    >
      <form
        class="dialog stack"
        role="dialog"
        aria-labelledby="operations-title"
        @submit.prevent="submit"
      >
        <div class="row">
          <h2 id="operations-title">
            {{
              edit
                ? "修改" + m.name + "点"
                : remove
                  ? "删除" + m.name + "点"
                  : "批量重新编号"
            }}
          </h2>
          <span class="grow" />
          <button type="button" aria-label="关闭" @click="close"><X /></button>
        </div>
        <template v-if="edit">
          <label
            >点名<input v-model="edit.code" required maxlength="160"
          /></label>
          <div class="trio">
            <label v-for="(_, i) in edit.xyz_m" :key="i"
              >{{ "XYZ"[i] }} (m)
              <input
                required
                type="number"
                v-model.number="edit.xyz_m[i]"
                step="any"
                :aria-label="'修改点' + 'XYZ'[i]"
              />
            </label>
          </div>
          <label>备注<textarea v-model="edit.note" /></label>
        </template>
        <p v-else-if="remove" class="deleteMessage">
          将删除{{ m.tab === "saved" ? "已保存的" : "预览中的" }}
          {{ remove.length }} 个 {{ m.name }}点（{{
            remove
              .slice(0, 3)
              .map((p) => p.code)
              .join("、")
          }}{{ remove.length > 3 ? " 等" : "" }}）。此操作无法撤销。
        </p>
        <template v-else>
          <div class="pair">
            <label
              >编号前缀<input v-model="prefix" required maxlength="150"
            /></label>
            <label
              >起始编号<input
                v-model.number="start"
                required
                step="1"
                type="number"
                min="0"
                max="999999999"
            /></label>
          </div>
          <label
            >规划顺序
            <select v-model="order">
              <option value="spatial">空间就近</option>
              <option value="current">保留清单顺序</option>
            </select>
          </label>
          <small v-if="order === 'spatial'"
            >从最靠近原点的选中点出发，比较邻近点路线和同起点的蛇形路线，采用累计距离较短的一条。</small
          >
          <div class="routePreview">
            <b
              >所选 {{ route.length }} 个 {{ m.name }}点 · 直线累计
              {{ pathLength(route).toFixed(2) }} m</b
            >
            <div v-if="validRange">
              {{ pointCode(prefix, start) }} →
              {{ pointCode(prefix, start + route.length - 1) }}
            </div>
          </div>
          <p>
            仅调整所选点的编号和顺序，未选点保留原位。新计划按清单顺序生成。如需整体规划，请全选所有节点。
          </p>
        </template>
        <div class="row">
          <span class="grow" />
          <button type="button" class="outline" @click="close" :disabled="busy">
            取消
          </button>
          <button
            type="submit"
            class="primary"
            :class="{ destructive: remove }"
            :disabled="busy"
          >
            {{ edit ? "保存修改" : remove ? "确认删除" : "确认重新编号" }}
          </button>
        </div>
      </form>
    </div>
  </aside>
</template>
<style scoped>
.records {
  gap: 13px;
  min-width: 0;
}
.kind {
  font-size: 12px;
  background: var(--shade);
  color: var(--accent);
  border-radius: 7px;
  padding: 4px 10px;
  font-weight: 600;
}
.switch button {
  padding-inline: 5px;
}
.bulk {
  font-size: 12px;
}
.bulk > .row {
  justify-content: space-between;
  gap: 5px;
}
.bulk label {
  display: flex;
  gap: 4px;
  align-items: center;
  cursor: pointer;
  font-size: 12px;
}
input[type="checkbox"] {
  accent-color: var(--accent);
  margin: 0;
  cursor: pointer;
  width: 15px;
  height: 15px;
  flex: none;
}
.selection {
  display: grid;
  gap: 7px;
  margin-top: 9px;
  background: var(--soft);
  border-radius: 8px;
  padding: 8px;
}
.selection .row {
  gap: 4px;
}
.selection .outline {
  flex: 1;
  gap: 3px;
  padding: 7px 4px;
}
.selection .outline svg {
  width: 15px;
}
.danger {
  color: var(--bad);
}
.danger:hover {
  background: var(--warn-bg);
}
.item {
  display: flex;
  gap: 6px;
  align-items: center;
  padding-left: 1px;
}
.item button {
  min-width: 0;
  gap: 6px;
  flex: 1;
  padding: 9px 6px;
}
.item button small {
  margin-left: auto;
  white-space: normal;
  overflow-wrap: anywhere;
  text-align: right;
  line-height: 1.4;
}
.item svg {
  width: 13px;
  color: var(--muted);
}
.item.marked {
  background: var(--soft);
}
.selectedCode {
  min-width: 0;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
}
.deleteMessage,
.routePreview {
  overflow-wrap: anywhere;
}
.routePreview {
  padding: 12px 16px;
  border-radius: 8px;
  background: var(--shade);
  color: var(--accent);
}
</style>
