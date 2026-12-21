<script setup lang="ts">
import { computed, ref, shallowRef, watch, onMounted, onUnmounted } from "vue";
import { api, action, busy, error } from "./api";
import {
  statuses,
  stamp,
  numberText,
  bytesText,
  publicationText,
  publishedTemplate,
  type RecordItem,
  type Impact,
} from "./catalog";
import CatalogSpace from "./CatalogSpace.vue";
import {
  Search,
  MapPin,
  ListTree,
  Radio,
  ArrowUpDown,
  Bookmark,
} from "lucide-vue-next";
const props = defineProps<{
  filters: Record<string, string>;
  spatial: boolean;
}>();
const emit = defineEmits<{
  switch: [name: "空间" | "表格"];
  play: [item: RecordItem];
  locate: [item: RecordItem];
  changed: [];
}>();
const operations = {
  csv: "导出 CSV",
  note: "追加备注",
  retake: "加入复采清单",
  recycle: "移入回收站",
} as const;
type Op = keyof typeof operations;
type Filter = Record<string, string | number | null>;
type Preview = {
  items: number;
  affected: number;
  blocked: [string, string][];
  jobs: number;
  lanes: number;
  impacts: (Impact & { id: string })[];
  token: string;
};
const keys = {
  project_id: "项目 ID",
  scene_version_id: "场景 ID",
  job_id: "Job ID",
  task_id: "Task ID",
  package_id: "Package ID",
  plan_version_id: "计划 ID",
} as const;
const fields = {
  tx: "BS 点号或设备",
  rx: "UE 点号或角色",
  phy: "PHY",
  device: "设备 ID 或别名",
  batch: "运行 / 会话 / 重启 ID",
};
const metrics = {
  channel: "信道",
  z: "高度 m",
  min_rssi: "最低 RSSI (dBm)",
  min_snr: "最低估计 SNR (dB)",
  min_corr: "最低相关性 P05",
};
const orderBy = {
  triggered_at: "采集时间",
  ordinal: "站次",
  location_code: "UE 点",
  rssi: "RSSI",
  snr: "估计 SNR",
  corr: "相关性",
};
const f = ref<Filter>({ status: "", template: "", ...props.filters }),
  start = ref(""),
  end = ref(""),
  name = ref(""),
  saved = ref<{ name: string; filters: Filter }[]>([]);
const filters = computed(() => {
  const result: Filter = {};
  for (const [k, v] of Object.entries(f.value))
    if (v != null && v !== "") result[k] = v;
  if (start.value) result.after = new Date(start.value).getTime();
  if (end.value) result.before = new Date(end.value).getTime();
  return result;
});
const limit = 40,
  offset = ref(0),
  sort = ref("triggered_at"),
  descending = ref(true);
const list = shallowRef<RecordItem[]>([]),
  total = ref(0),
  packages = ref(0),
  loading = ref(false),
  pin = ref<RecordItem>();
const marked = ref(new Set<string>()),
  entire = ref(false),
  message = ref(""),
  preview = ref<Preview>(),
  operation = ref<Op>("csv"),
  note = ref("");
const all = computed(
  () =>
    list.value.length > 0 && list.value.every((i) => marked.value.has(i.id)),
);
const count = computed(() => (entire.value ? total.value : marked.value.size));
const base = computed(() => ({
  filters: filters.value,
  sort: sort.value,
  descending: descending.value,
}));
const payload = computed(() => ({
  ...base.value,
  operation: operation.value,
  ids: entire.value ? null : [...marked.value],
  note: note.value,
}));
const warning = computed(
  () => preview.value?.blocked.length || loading.value || busy.value,
);
let version = 0,
  timer = 0;
function clear() {
  marked.value.clear();
  entire.value = false;
  preview.value = undefined;
}
function choose(id: string, yes: boolean) {
  if (yes) marked.value.add(id);
  else marked.value.delete(id);
}
function toggle() {
  const value = !all.value;
  list.value.forEach((r) => choose(r.id, value));
}
function layer(item: RecordItem) {
  pin.value = item;
  emit("switch", "空间");
}
async function load() {
  const rev = ++version;
  loading.value = true;
  try {
    const res = await api("catalog/search", {
      ...base.value,
      offset: offset.value,
      limit,
    });
    if (rev !== version) return;
    if (res.total && offset.value >= res.total) {
      offset.value = 0;
      return;
    }
    list.value = res.items;
    total.value = res.total;
    packages.value = res.packages;
    pin.value = list.value.find((r) => r.id === pin.value?.id) || list.value[0];
  } catch (e) {
    if (rev === version) {
      error.value = (e as Error).message;
      list.value = [];
      pin.value = undefined;
      total.value = 0;
      packages.value = 0;
    }
  } finally {
    if (rev === version) loading.value = false;
  }
}
watch(filters, () => {
  message.value = count.value ? "筛选条件已变更，已清空跨页勾选。" : "";
  clear();
  pin.value = undefined;
  offset.value = 0;
});
watch([base, offset], () => {
  version++;
  loading.value = true;
  clearTimeout(timer);
  timer = window.setTimeout(load, 180);
});
watch(payload, () => (preview.value = undefined));
function local(ms: string | number | null) {
  if (typeof ms !== "number") return "";
  const d = new Date(ms);
  return new Date(ms - d.getTimezoneOffset() * 60000)
    .toISOString()
    .slice(0, 16);
}
function use(next: Filter) {
  const { after, before, ...rest } = next;
  start.value = local(after);
  end.value = local(before);
  f.value = { status: "", template: "", ...rest };
}
watch(() => props.filters, use);
defineExpose({
  refresh() {
    clear();
    return load();
  },
});
async function presets() {
  saved.value = (await api("catalog/filters")).items;
}
function save() {
  action(async () => {
    await api("catalog/filters", { name: name.value, filters: filters.value });
    await presets();
    name.value = "";
    message.value = "已保存到当前操作人。";
  });
}
function inspect() {
  const snapshot = payload.value;
  action(async () => {
    const r = await api("catalog/preview", snapshot);
    if (snapshot === payload.value) preview.value = r;
  });
}
function run() {
  const pre = preview.value;
  if (!pre) return;
  const body = { ...payload.value, token: pre.token };
  action(async () => {
    preview.value = undefined;
    const result = await api("catalog/execute", body);
    if (body.operation === "csv") {
      const href = URL.createObjectURL(
        new Blob([result.csv], { type: "text/csv;charset=utf-8" }),
      );
      const a = document.createElement("a");
      a.href = href;
      a.download = "CSI-Lab-items.csv";
      a.click();
      window.setTimeout(() => URL.revokeObjectURL(href), 1000);
      message.value = "已导出 " + result.count + " 行，时间使用 UTC。";
      return;
    }
    message.value =
      body.operation === "retake"
        ? "已创建 " +
          result.count +
          " 份复采清单。请在对应 Job 的联合采集中核对。"
        : body.operation === "note"
          ? "已为 " + result.count + " 组追加备注。"
          : "已移入回收站，共 " + result.count + " 组。";
    clear();
    note.value = "";
    await load();
    emit("changed");
  });
}
onMounted(() => {
  void load();
  void presets().catch((e) => (error.value = e.message));
});
onUnmounted(() => {
  version++;
  clearTimeout(timer);
});
</script>
<template>
  <div class="explorer">
    <div class="line">
      <label class="find"
        ><Search /><input
          aria-label="跨任务搜索"
          placeholder="项目、Job、Task、点号、备注或 ID"
          type="search"
          v-model.trim="f.q"
      /></label>
      <select aria-label="记录状态" v-model="f.status">
        <option value="">全部审核状态</option>
        <option v-for="(s, k) in statuses" :key="k" :value="k">{{ s }}</option>
      </select>
      <select aria-label="已发布模板" v-model="f.template">
        <option value="">全部模板记录</option>
        <option value="yes">有已补偿的发布版本</option>
        <option value="no">有未补偿的发布版本</option>
        <option value="mixed">两种发布版本都有</option>
        <option value="unknown">无模板记录</option>
      </select>
      <select
        aria-label="常用筛选"
        value=""
        @change="
          (e) => {
            const el = e.target as HTMLSelectElement;
            if (el.value) use(saved[Number(el.value) - 1].filters);
            el.value = '';
          }
        "
      >
        <option value="">常用筛选</option>
        <option v-for="(s, i) in saved" :value="i + 1" :key="s.name">
          {{ s.name }}
        </option>
      </select>
      <button class="outline" @click="use({ status: '', template: '' })">
        清空条件
      </button>
    </div>
    <div class="line">
      <template v-for="(label, k) in keys" :key="k"
        ><button
          class="chip"
          v-if="f[k]"
          @click="delete f[k]"
          :title="String(f[k])"
        >
          {{ label }} · {{ String(f[k]).slice(-8) }} ×
        </button></template
      >
    </div>
    <details>
      <summary>组合筛选 · {{ Object.keys(filters).length }} 项</summary>
      <div class="fields">
        <label v-for="(label, k) in fields" :key="k"
          >{{ label }}<input type="search" v-model.trim="f[k]"
        /></label>
        <label v-for="(label, k) in metrics" :key="k"
          >{{ label }}<input type="number" step="any" v-model.number="f[k]"
        /></label>
        <label
          >链路方向<select v-model="f.direction">
            <option value="">全部</option>
            <option value="DL">下行 DL</option>
            <option value="UL">上行 UL</option>
          </select></label
        >
        <label>UE 角色<input type="search" v-model.trim="f.role" /></label>
        <label
          >起始时间（本地）<input
            type="datetime-local"
            v-model="start" /></label
        ><label
          >结束时间（不含）<input type="datetime-local" v-model="end"
        /></label>
      </div>
      <div class="line">
        <input
          placeholder="常用条件名称"
          aria-label="常用条件名称"
          v-model.trim="name"
          maxlength="160"
        /><button class="outline" :disabled="!name || busy" @click="save">
          <Bookmark />保存当前条件</button
        ><small
          >同名条件会更新。模板筛选只看该路成功发布的
          H5，任一版本符合即命中。</small
        >
      </div>
    </details>
    <div class="line counts">
      <b>{{ packages }} 组 Package · {{ total }} 条 Item</b>
      <span v-if="loading">读取中…</span>
      <span class="grow" />
      <template v-if="spatial">
        <select
          v-if="list.length"
          aria-label="空间范围示例记录"
          :value="pin?.id"
          @change="
            pin = list.find(
              (x) => x.id === ($event.target as HTMLSelectElement).value,
            )
          "
        >
          <option v-for="r in list" :value="r.id" :key="r.id">
            {{ r.job_name }} · {{ r.task_name || r.tx_code }} · {{ r.role }} /
            {{ r.location_code }} · {{ r.id.slice(-6) }}
          </option>
        </select>
        <button class="outline" @click="emit('switch', '表格')">
          返回表格选点
        </button></template
      >
      <template v-else
        ><select aria-label="排序依据" v-model="sort">
          <option v-for="(v, k) in orderBy" :value="k" :key="k">{{ v }}</option>
        </select>
        <button class="outline" @click="descending = !descending">
          <ArrowUpDown />{{ descending ? "降序" : "升序" }}
        </button></template
      >
    </div>
    <p v-if="message" role="status">{{ message }}</p>
    <p v-if="!total && !loading">当前筛选下没有采集记录。</p>
    <template v-if="spatial"
      ><CatalogSpace
        v-if="pin"
        :item="pin"
        :filters="filters"
        @play="emit('play', $event)"
        @locate="emit('locate', $event)"
    /></template>
    <template v-else-if="total">
      <div class="line batch">
        <label
          ><input
            type="checkbox"
            :checked="all || entire"
            :disabled="entire"
            @change="toggle"
          />
          本页</label
        >
        <label
          ><input type="checkbox" v-model="entire" @change="marked.clear()" />
          筛选全集</label
        >
        <strong>已选 {{ count }} 条</strong>
        <button class="link" @click="clear" :disabled="!count">取消勾选</button
        ><span class="grow" />
        <select aria-label="批量操作" v-model="operation" @change="note = ''">
          <option v-for="(label, key) in operations" :key="key" :value="key">
            {{ label }}
          </option>
        </select>
        <input
          v-if="operation === 'note' || operation === 'recycle'"
          v-model.trim="note"
          :maxlength="operation === 'recycle' ? 160 : 1000"
          :placeholder="operation === 'note' ? '追加到整组的备注' : '回收原因'"
        />
        <button
          class="primary"
          :disabled="
            busy ||
            !count ||
            loading ||
            (['note', 'recycle'].includes(operation) && !note)
          "
          @click="inspect"
        >
          预览影响
        </button>
      </div>
      <div class="confirm" v-if="preview" role="region" aria-label="批量预检">
        <b>{{ operations[operation] }} · 命中 {{ preview.items }} 条 Item</b>
        <p v-if="operation === 'retake'">
          同站去重后 {{ preview.affected }} 站，按 {{ preview.jobs }} 个 Job
          建立队列。各站按原计划复采所有方向和分组，默认逐组审核，不自动启动设备。
        </p>
        <p v-if="operation === 'note'">
          按 Package 去重后追加到
          {{ preview.affected }} 组，保留原备注及操作人。
        </p>
        <p v-if="operation === 'csv'">
          导出 {{ preview.affected }} 行 · UTC · 含计划版本与审核版本。
        </p>
        <template v-if="operation === 'recycle'"
          ><p>
            整组回收 {{ preview.affected }} 个 Package，涉及
            {{ preview.lanes }} 条 Item。保留 30 天，到期需人工清理。
          </p>
          <details>
            <summary>逐组影响</summary>
            <p v-for="p in preview.impacts" :key="p.id">
              {{ p.id }} · {{ p.counts.items }} 路 · {{ p.counts.queues }} 队列
              · {{ p.counts.updated_datasets }} 草稿 ·
              {{ p.counts.releases }} 发布 · 独占
              {{ bytesText(p.exclusive_bytes) }} ·
              {{ p.shared_files }} 个共享文件
            </p>
          </details></template
        >
        <p class="danger" v-for="([id, why], i) in preview.blocked" :key="i">
          {{ id }} · {{ why }}
        </p>
        <div class="line">
          <button class="outline" @click="preview = undefined">取消</button
          ><button class="primary" :disabled="!!warning" @click="run">
            确认{{ operations[operation] }}
          </button>
        </div>
      </div>
      <div class="table" :inert="loading">
        <table>
          <thead>
            <tr>
              <th>选择</th>
              <th>采集时间 / 审核</th>
              <th>项目 / Job / Task</th>
              <th>UE 点 / 设备</th>
              <th>BS / 无线配置</th>
              <th>RSSI / SNR</th>
              <th>相关性 P05</th>
              <th>H5 发布记录 / 备注</th>
              <th>查看</th>
            </tr>
          </thead>
          <tbody>
            <tr
              v-for="r in list"
              :key="r.id"
              :class="{ marked: entire || marked.has(r.id) }"
            >
              <td>
                <input
                  type="checkbox"
                  :aria-label="'选择 ' + r.id"
                  :checked="entire || marked.has(r.id)"
                  :disabled="entire"
                  @change="
                    choose(r.id, ($event.target as HTMLInputElement).checked)
                  "
                />
              </td>
              <td>
                {{ stamp(r.triggered_at)
                }}<small
                  >{{ statuses[r.status] }} ·
                  {{
                    r.review_revision
                      ? "审核 V" + r.review_revision
                      : "尚无审核版本"
                  }}</small
                >
              </td>
              <td :title="r.id">
                {{ r.project_name }} / {{ r.job_name
                }}<small
                  >{{ r.task_name || r.tx_code }} · 计划 V{{ r.revision }} · 第
                  {{ r.ordinal }} 站</small
                >
              </td>
              <td>
                {{ r.role }} · {{ r.location_code
                }}<small>{{ r.ue_label }} · {{ r.z }} m</small>
              </td>
              <td>
                {{ r.direction === "UL" ? "上行" : "下行" }} · {{ r.tx_code }} ·
                CH {{ r.channel
                }}<small>{{ r.bs_label }} · {{ r.phy }} · {{ r.ltf }}</small>
              </td>
              <td>
                {{ numberText(r.rssi) }} dBm<small
                  >{{ numberText(r.snr) }} dB</small
                >
              </td>
              <td>
                {{ numberText(r.corr, 4)
                }}<small>{{ r.algorithm || "未记录" }}</small>
              </td>
              <td>
                <details v-if="r.publications.length" class="published">
                  <summary>
                    {{ r.publications.length }} 版 ·
                    {{ publishedTemplate[r.template] }}
                  </summary>
                  <small v-for="p in r.publications" :key="p.release_id">{{
                    publicationText(p, r.review_id)
                  }}</small>
                </details>
                <span v-else>该路未发布</span>
                <small>{{
                  [r.package_note, r.note, r.annotations]
                    .filter(Boolean)
                    .join(" / ")
                }}</small>
              </td>
              <td>
                <div class="line">
                  <button
                    class="link"
                    @click="layer(r)"
                    title="空间定位"
                    aria-label="空间定位"
                  >
                    <MapPin /></button
                  ><button
                    class="link"
                    @click="emit('play', r)"
                    :disabled="r.status === 'collecting' || busy"
                    title="单组回放"
                    aria-label="单组回放"
                  >
                    <Radio /></button
                  ><button
                    class="link"
                    @click="emit('locate', r)"
                    title="定位层级"
                    aria-label="定位层级"
                  >
                    <ListTree />
                  </button>
                </div>
              </td>
            </tr>
          </tbody>
        </table>
      </div>
      <div class="line foot">
        <small
          >强度取质检窗口中位数，估计 SNR 取 RSSI
          和噪声底中位数之差。缺测值不按零计算。模板补偿仅作用于发布的派生数据，原始
          CSI 不变。</small
        ><span class="grow" />
        <button
          class="outline"
          :disabled="!offset || loading"
          @click="offset -= limit"
        >
          上一页</button
        >{{ offset / limit + 1 }} / {{ Math.ceil(total / limit)
        }}<button
          class="outline"
          :disabled="offset + limit >= total || loading"
          @click="offset += limit"
        >
          下一页
        </button>
      </div>
    </template>
  </div>
</template>
<style scoped>
.explorer {
  flex: 1;
  overflow: auto;
  padding: clamp(12px, 1.6vw, 30px);
  min-width: 0;
  background: var(--page);
}
.line {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.find {
  display: flex;
  align-items: center;
  flex: 1;
  min-width: min(250px, 100%);
  position: relative;
}
.find svg {
  position: absolute;
  left: 12px;
  color: var(--muted);
}
.find input {
  width: 100%;
  padding-left: 36px;
}
input,
select {
  max-width: 100%;
  width: auto;
  min-width: 0;
}
input[type="checkbox"] {
  accent-color: var(--action);
}
.chip {
  font-size: 12px;
  background: var(--shade);
  color: var(--accent);
  margin-top: 8px;
}
details {
  margin-top: 12px;
  padding: 10px 14px;
  border: 1px solid var(--line);
  border-radius: 9px;
  background: var(--panel);
}
summary {
  color: var(--accent);
  cursor: pointer;
  font-weight: 600;
}
.published {
  margin: 0;
  padding: 0;
  background: transparent;
  border: 0;
}
.published small {
  margin-top: 8px;
  white-space: pre-line;
}
.fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(205px, 100%), 1fr));
  gap: 10px;
  margin: 14px 0;
}
.fields label {
  display: grid;
  gap: 5px;
  min-width: 0;
  font-size: 13px;
}
.counts,
.foot {
  margin: 14px 0;
}
.batch {
  background: var(--soft);
  border: 1px solid var(--line);
  padding: 10px;
  border-radius: 10px 10px 0 0;
}
.confirm {
  background: var(--shade);
  border: 1px solid var(--line);
  padding: 14px;
  overflow-wrap: anywhere;
}
.confirm details {
  max-height: 200px;
  overflow: auto;
  margin: 8px 0;
}
.table {
  overflow: auto;
  max-height: 60vh;
  border: 1px solid var(--line);
  border-top: none;
  background: var(--panel);
  border-radius: 0 0 10px 10px;
}
table {
  width: 100%;
  border-spacing: 0;
  text-align: left;
  font-size: 13px;
  min-width: 1080px;
}
th,
td {
  padding: 12px 10px;
  border-bottom: 1px solid var(--line);
  max-width: 280px;
  overflow-wrap: anywhere;
}
th {
  position: sticky;
  top: 0;
  background: var(--panel);
  color: var(--secondary);
  white-space: nowrap;
}
td:last-child {
  min-width: 146px;
}
td button {
  padding: 6px;
}
tr.marked {
  background: var(--shade);
}
small {
  display: block;
  color: var(--muted);
  font-size: 12px;
}
.danger {
  color: var(--bad);
}
</style>
