<script setup lang="ts">
import CalibrationCard from "./CalibrationCard.vue";
import { ref, computed, onMounted, onUnmounted, watch } from "vue";
import { Check, Plus, Download, Layers3 } from "lucide-vue-next";
import {
  type Scene,
  type Site,
  api,
  action,
  allPages,
  busy,
  error,
} from "./api";
import type { Task, Job } from "./planning";
import ResponsePlot from "./ResponsePlot.vue";
import Viewer from "./Viewer.vue";
const viewing = ref("");
const templateOK = ref(false);
const props = defineProps<{ scene: Scene }>();
const sid = props.scene.scene_version_id;
const root = "scenes/" + sid + "/";
const tasks = ref<(Task & { job: string })[]>([]),
  tx = ref<Record<string, string>>({}),
  sites = ref<Site[]>([]);
function blank() {
  return {
    scene_version_id: sid,
    name: "",
    plan_version_ids: [] as string[],
    location_ids: [] as string[],
    target_role: "B",
    roles: ["B"],
    layout: "by_rx_tx",
    recipe: {
      strategy: "auto",
      first: 1,
      last: null as number | null,
      packet: null as number | null,
      processing: {
        align: true,
        slope: true,
        normalize: false,
        template: false,
      },
    },
  };
}
const options = [
  ["align", "公共相位"],
  ["slope", "去斜率"],
  ["template", "模板补偿"],
  ["normalize", "归一幅度"],
] as const;
const spec = ref(blank()),
  recipe = computed(() => spec.value.recipe),
  draft = ref(),
  list = ref<any[]>([]),
  releases = ref<any[]>([]);
const path = computed(() => "datasets/" + draft.value?.dataset_id);
const phase = ref(0),
  mode = ref("latest"),
  preview = ref(),
  validated = ref(),
  note = ref(""),
  matrix = ref(),
  plot = ref();
const rounds = ref<Record<string, number>>({}),
  page = ref(0),
  pageSize = 12,
  candidates = ref(),
  filter = ref(""),
  missingOffset = ref(0);
const partial = computed(
  () => !!(validated.value?.missing_cells || validated.value?.missing_stations),
);
const unit = computed(() =>
  matrix.value?.groups.some((g: any) => g.config.direction === "UL")
    ? "组"
    : "站",
);
const labels: Record<string, string> = {
  ready: "已发布",
  cancelled: "已取消",
  failed: "失败",
  running: "写入中",
  queued: "排队中",
};
const plans = computed(() =>
  tasks.value.filter((t) =>
    spec.value.plan_version_ids.includes(t.active_plan_version_id!),
  ),
);
function direction(value?: string) {
  return value === "UL" ? "上行 UL" : value === "BOTH" ? "双向" : "下行 DL";
}
function slot(value: { direction: string; roles: string[] }) {
  return direction(value.direction) + " · UE " + value.roles.join(" + ");
}
const roles = computed(
  () =>
    plans.value[0]?.radio.rx
      .map((r) => r.role)
      .filter((r) =>
        plans.value.every((t) => t.radio.rx.some((a) => a.role === r)),
      ) || [],
);
const saved = computed(
  () => JSON.stringify(spec.value) === JSON.stringify(draft.value?.spec),
);
function fixRoles() {
  let s = spec.value;
  if (!roles.value.includes(s.target_role))
    s.target_role = roles.value[0] || "";
  s.roles = [
    ...new Set([
      s.target_role,
      ...s.roles.filter((r) => roles.value.includes(r)),
    ]),
  ];
}
function target() {
  spec.value.roles = [spec.value.target_role];
}
watch([mode, rounds], () => (preview.value = undefined), { deep: true });
watch(
  spec,
  () => {
    validated.value = preview.value = plot.value = undefined;
  },
  { deep: true },
);
let alive = true,
  timer = 0;
onUnmounted(() => {
  alive = false;
  clearTimeout(timer);
});
async function history() {
  clearTimeout(timer);
  if (!draft.value) return;
  const url = path.value;
  const result = await api(url + "/releases");
  if (!alive || url !== path.value) return;
  releases.value = result.items;
  if (releases.value.some((r) => ["queued", "running"].includes(r.state)))
    timer = window.setTimeout(
      () => history().catch((e) => (error.value = e.message)),
      950,
    );
}
async function refresh() {
  list.value = (await api("datasets?scene_version_id=" + sid)).items;
}
async function candidatesPage(i = 0) {
  const result = await api(
    path.value +
      "/candidates?excluded=true&limit=" +
      pageSize +
      "&cursor=" +
      i +
      (filter.value ? "&location_id=" + filter.value : ""),
  );
  if (result.version !== draft.value.version)
    throw Error("草稿已更新，请重新打开。");
  candidates.value = result;
  page.value = i;
}
async function open(id = "", step = 0) {
  const d = id ? await api("datasets/" + id) : undefined;
  draft.value = d;
  spec.value = d ? structuredClone(d.spec) : blank();
  releases.value = [];
  matrix.value =
    plot.value =
    validated.value =
    preview.value =
    candidates.value =
      undefined;
  phase.value = step;
  mode.value = "latest";
  filter.value = "";
  note.value = "";
  if (!id) return;
  await history();
  const selection = await api(path.value + "/selection");
  rounds.value = selection.rounds;
  mode.value = Object.keys(rounds.value).length ? "manual" : "latest";
  await candidatesPage();
}
onMounted(async () => {
  try {
    const [jobs, t, r] = await Promise.all([
      api(root + "jobs"),
      allPages<Site>(root + "tx-sites?all_jobs=true"),
      allPages<Site>(root + "locations?all_jobs=true"),
      refresh(),
    ]);
    const names = new Map((jobs.items as Job[]).map((j) => [j.job_id, j.name]));
    function labels(points: Site[]) {
      const count = new Map<string, number>();
      for (const s of points) count.set(s.code, (count.get(s.code) ?? 0) + 1);
      return points.map((s) => {
        if (count.get(s.code) === 1) return s;
        const layout = s.job_id
          ? (names.get(s.job_id) ?? "Job") + " · " + s.job_id.slice(0, 6)
          : "原共享布局";
        return { ...s, code: s.code + " · " + layout };
      });
    }
    tx.value = Object.fromEntries(
      labels(t).map((a) => [a.tx_site_id!, a.code]),
    );
    sites.value = labels(r);
    for (const j of jobs.items as Job[]) {
      const data = await api("jobs/" + j.job_id + "/tasks");
      tasks.value.push(
        ...data.items
          .filter((v: Task) => v.active_plan_version_id)
          .map((v: Task) => ({ ...v, job: j.name })),
      );
    }
    if (list.value[0] && alive) await open(list.value[0].dataset_id);
  } catch (e) {
    error.value = (e as Error).message;
  }
});
async function save() {
  if (saved.value) {
    phase.value = 1;
    return;
  }
  const data = structuredClone(JSON.parse(JSON.stringify(spec.value)));
  data.recipe.last ||= null;
  if (data.recipe.strategy !== "manual") data.recipe.packet = null;
  const d = draft.value
    ? await api(path.value, data, "PATCH", draft.value.version)
    : await api("datasets", data);
  await refresh();
  await open(d.dataset_id, 1);
}
function choice() {
  return {
    mode: mode.value,
    picks:
      mode.value === "manual"
        ? Object.entries(rounds.value).map(([package_id, round_no]) => ({
            package_id,
            round_no,
          }))
        : [],
  };
}
async function inspect() {
  preview.value = await api(path.value + "/selection-preview", choice());
}
async function choose() {
  const d = await api(
    path.value + "/selection",
    { ...choice(), preview_hash: preview.value.preview_hash },
    "PUT",
    draft.value.version,
  );
  const id = draft.value.dataset_id;
  await refresh();
  await open(id, d.selected ? 2 : 1);
  if (d.selected) await load(0);
}
async function load(offset: number) {
  matrix.value = await api(path.value + "/matrix?limit=12&cursor=" + offset);
  missingOffset.value = offset;
}
async function validate() {
  validated.value = undefined;
  validated.value = await api(path.value + "/validate", {});
}
async function publish() {
  await api(
    path.value + "/releases",
    {
      validation_hash: validated.value.validation_hash,
      completeness: partial.value ? "partial" : "complete",
      note: note.value,
    },
    "POST",
    draft.value.version,
  );
  validated.value = undefined;
  await history();
}
async function cancel(r: any) {
  const reason = prompt("取消原因");
  if (reason?.trim())
    await api("works/" + r.work_id + "/cancel", { reason }, "POST", r.version);
  await history();
}
async function display(c: any) {
  plot.value = await api(path.value + "/preview", {
    version: draft.value.version,
    package_id: c.package_id,
  });
}
function stage(i: number) {
  action(async () => {
    if (i === 2) await load(0);
    phase.value = i;
  });
}
</script>
<template>
  <Viewer v-if="viewing" :release="viewing" @close="viewing = ''" />
  <main v-else class="datasets">
    <div class="row">
      <Layers3 />
      <h2>场景数据集</h2>
      <select
        aria-label="打开草稿"
        :disabled="busy"
        :value="draft?.dataset_id || ''"
        @change="action(() => open(($event.target as HTMLSelectElement).value))"
      >
        <option value="">新建草稿</option>
        <option v-for="d in list" :value="d.dataset_id">
          {{ d.name }} · v{{ d.version }}
        </option>
      </select>
      <button class="outline" :disabled="busy" @click="action(() => open())">
        <Plus />新建草稿
      </button>
    </div>
    <div class="workspace">
      <section>
        <div class="steps">
          <button
            v-for="(name, i) in ['范围与处理', '选样', '检查与发布']"
            :class="{ on: i === phase }"
            :disabled="busy || (i > 0 && !saved)"
            @click="stage(i)"
          >
            0{{ i + 1 }}　{{ name }}
          </button>
        </div>
        <fieldset :disabled="busy">
          <template v-if="phase === 0">
            <div class="fields">
              <label
                >数据集名称<input
                  v-model.trim="spec.name"
                  placeholder="例如 教四 115 · 首轮"
              /></label>
              <label
                >组织方式<select v-model="spec.layout">
                  <option value="by_rx_tx">UE 点位 × BS</option>
                  <option value="independent">独立链路</option>
                </select></label
              >
            </div>
            <h3>生效计划</h3>
            <p v-if="!tasks.length">先在采集计划中发布任务。</p>
            <div class="plans">
              <label class="tick line" v-for="t in tasks"
                ><input
                  type="checkbox"
                  v-model="spec.plan_version_ids"
                  :value="t.active_plan_version_id"
                  @change="fixRoles"
                />{{ t.job }} · BS {{ tx[t.tx_site_id] }} ·
                {{ direction(t.radio.direction) }}
                <b>{{ t.radio.phy }} · CH {{ t.radio.channel }}</b>
                <small
                  >UE {{ t.radio.rx.map((r) => r.role).join(" + ") }} ·
                  {{ t.capture.target_count }}
                  {{
                    t.radio.rx.length === 1 || t.radio.direction === "UL"
                      ? "包 / 组"
                      : t.radio.direction === "BOTH"
                        ? "对（下行）或包（每个上行组）"
                        : "对"
                  }}
                  · {{ t.task_id.slice(-6) }}</small
                ></label
              >
            </div>
            <div v-if="plans.length" class="fields">
              <label
                >目标 UE<select v-model="spec.target_role" @change="target">
                  <option v-for="r in roles">{{ r }}</option>
                </select></label
              >
              <div>
                <b>导出 UE 链路</b>
                <div class="row">
                  <label class="tick" v-for="r in roles"
                    ><input
                      type="checkbox"
                      :disabled="r === spec.target_role"
                      v-model="spec.roles"
                      :value="r"
                    />{{ r }} 路</label
                  >
                </div>
              </div>
            </div>
            <details>
              <summary>
                限定 UE 点位 · {{ spec.location_ids.length || "全部" }}
              </summary>
              <select aria-label="目标点" multiple v-model="spec.location_ids">
                <option v-for="s in sites" :value="s.location_id">
                  {{ s.code }} · {{ s.xyz_m.join(", ") }} m
                </option></select
              ><button @click="spec.location_ids = []">使用计划所有点</button>
            </details>
            <h3>录制窗口</h3>
            <div class="fields">
              <label
                >帧策略<select v-model="recipe.strategy">
                  <option value="auto">自动代表帧</option>
                  <option value="manual">锁定实测包</option>
                  <option value="sequence">保留序列</option>
                  <option value="mean">复数均值</option>
                </select></label
              >
              <label v-if="recipe.strategy === 'manual'"
                >包序位<input
                  type="number"
                  min="1"
                  v-model.number="recipe.packet"
              /></label>
              <label
                >首包<input type="number" min="1" v-model.number="recipe.first"
              /></label>
              <label
                >尾包<input
                  type="number"
                  min="1"
                  placeholder="至末尾"
                  v-model.number="recipe.last"
              /></label>
            </div>
            <div class="row">
              <label class="tick" v-for="[k, n] in options"
                ><input type="checkbox" v-model="recipe.processing[k]" />{{
                  n
                }}</label
              >
            </div>
            <CalibrationCard
              v-if="plans.length"
              :tasks="plans.map((t) => t.task_id)"
              :roles="spec.roles"
              :enabled="recipe.processing.template"
              @compatible="templateOK = $event"
            />
            <p v-if="recipe.processing.template && !templateOK">
              请取消补偿或拆分为支持的配置后再保存。
            </p>
            <p>
              上下行自动分组。下行按目标 UE 的位置聚合同包记录，上行按每个 UE
              的实际发射点分别入选。分时测量不具备相位相干性。去斜率会移除线性传播时延，模板可能包含参考环境多径。{{
                recipe.strategy === "mean" && !recipe.processing.align
                  ? "未对齐时复数均值可能相消。"
                  : ""
              }}
            </p>
            <div>
              <button
                class="primary"
                :disabled="
                  !spec.name ||
                  !roles.length ||
                  (recipe.processing.template && !templateOK)
                "
                @click="action(save)"
              >
                {{ saved ? "进入选样" : "保存并选样" }}
              </button>
            </div>
          </template>
          <template v-if="phase === 1">
            <div class="row">
              <select aria-label="选样规则" v-model="mode">
                <option value="latest">每站各组最新通过</option>
                <option value="all">全部通过记录</option>
                <option value="manual">手动指定轮次</option>
              </select>
              <select
                aria-label="筛选位置"
                v-model="filter"
                @change="action(() => candidatesPage())"
              >
                <option value="">显示所有位置</option>
                <option v-for="s in sites" :value="s.location_id">
                  {{ s.code }}
                </option>
              </select>
              <button
                v-if="mode === 'manual'"
                class="outline"
                @click="rounds = {}"
              >
                清空选择
              </button>
            </div>
            <p>
              批量规则作用于整个草稿。筛选仅影响列表。不同 BS
              的复测请手动指定同一位置的对应轮次。
            </p>
            <div v-if="candidates">
              <div v-for="c in candidates.items" class="line row">
                <input
                  v-if="mode === 'manual'"
                  type="checkbox"
                  :aria-label="'选择 ' + c.package_id"
                  :checked="!!rounds[c.package_id]"
                  :disabled="c.status !== 'accepted'"
                  @change="
                    rounds[c.package_id]
                      ? delete rounds[c.package_id]
                      : (rounds[c.package_id] = 1)
                  "
                /><strong
                  >{{ slot(c) }} · {{ c.code }} · BS
                  {{ tx[c.tx_site_id] }}</strong
                ><small
                  >{{ new Date(c.triggered_at).toLocaleString() }} ·
                  {{ c.package_id.slice(-7) }}</small
                ><span class="grow" /><b
                  :class="{ warn: c.status !== 'accepted' }"
                  >{{
                    c.stale
                      ? "审核已更新"
                      : c.status === "accepted"
                        ? "已通过"
                        : c.status === "rejected"
                          ? "已拒收"
                          : "未通过"
                  }}</b
                ><label
                  v-if="mode === 'manual' && rounds[c.package_id] != null"
                  class="tick"
                  >轮次<input
                    type="number"
                    min="1"
                    v-model.number="rounds[c.package_id]"
                /></label>
              </div>
              <div class="row">
                <small>共 {{ candidates.total }} 组</small
                ><span class="grow" /><button
                  :disabled="!page"
                  @click="action(() => candidatesPage(page - pageSize))"
                >
                  上一页</button
                ><button
                  :disabled="!candidates.next_cursor"
                  @click="action(() => candidatesPage(page + pageSize))"
                >
                  下一页
                </button>
              </div>
            </div>
            <div class="row">
              <button class="outline" @click="action(inspect)">预览选择</button
              ><template v-if="preview"
                ><b
                  >选中 {{ preview.selected }} 组 · 新增 {{ preview.added }} ·
                  移除 {{ preview.removed }}</b
                ><span class="grow" /><button
                  class="primary"
                  @click="action(choose)"
                >
                  确认选择
                </button></template
              >
            </div>
          </template>
          <template v-else-if="matrix">
            <div class="row">
              <b>必采{{ unit }} {{ matrix.covered }} / {{ matrix.required }}</b
              ><span
                >缺 {{ matrix.missing_stations }} {{ unit }} ·
                {{ matrix.missing_cells }} 个空单元</span
              ><span class="grow" /><small
                >估计
                {{ (matrix.estimated_bytes / 1048576).toFixed(1) }} MB</small
              >
            </div>
            <progress :max="matrix.required || 1" :value="matrix.covered" />
            <div class="line row" v-for="g in matrix.groups">
              <b
                >{{ direction(g.config.direction) }} · CH
                {{ g.config.channel }} · {{ g.config.phy }}</b
              ><small>{{ g.scene_axes.join(" × ") }}</small
              ><span class="grow" /><strong>{{ g.shape.join(" × ") }}</strong>
            </div>
            <details>
              <summary>核对来源和缺口</summary>
              <div class="line row" v-for="c in matrix.items">
                {{ slot(c) }} · {{ c.code }} · BS {{ tx[c.tx_site_id] }} · 第
                {{ c.round_no }} 轮 <small>{{ c.package_id }}</small><button
                  @click="action(() => display(c))"
                >
                  对照频响
                </button>
              </div>
              <template v-if="plot"
                ><div v-for="(link, r) in plot.links">
                  {{ r }} 路 ·
                  {{ plot.event ? "序号 #" + plot.event.seq : "复数均值"
                  }}<ResponsePlot
                    :freq="plot.frequencies_hz"
                    :raw="link.raw"
                    :result="link.result"
                  /></div
              ></template>
              <p v-for="c in matrix.station_gaps">
                {{ slot(c) }} · {{ c.code }} · BS {{ tx[c.tx_site_id] }} · 第
                {{ c.ordinal }} 站未覆盖
              </p>
              <p v-for="c in matrix.cell_gaps">
                缺单元 ·
                {{
                  direction(
                    matrix.groups.find((g: any) => g.group_id === c[0])?.config
                      .direction,
                  )
                }}
                · {{ sites.find((s) => s.location_id === c[1])?.code }} ·
                {{ tx[c[3]] }} · 第 {{ c[2] }} 轮
              </p>
              <button
                :disabled="!missingOffset"
                @click="action(() => load(missingOffset - 12))"
              >
                上一页</button
              ><button
                :disabled="
                  missingOffset + 12 >=
                  Math.max(
                    matrix.selected,
                    matrix.missing_stations,
                    matrix.missing_cells,
                  )
                "
                @click="action(() => load(missingOffset + 12))"
              >
                下一页
              </button>
            </details>
            <div>
              <button
                class="outline"
                @click="action(validate)"
                :disabled="!matrix.selected"
              >
                验证源数据
              </button>
            </div>
            <template v-if="validated"
              ><p :class="{ warn: partial }">
                {{
                  partial
                    ? "存在缺测，文件将保留缺测标记。"
                    : "验证通过，可以完整发布。"
                }}
              </p>
              <label v-if="partial"
                >部分发布原因<input v-model.trim="note"
              /></label>
              <div>
                <button
                  class="primary"
                  :disabled="partial && !note"
                  @click="action(publish)"
                >
                  <Check />{{ partial ? "确认部分发布" : "发布完整数据集" }}
                </button>
              </div></template
            >
          </template>
        </fieldset>
      </section>
      <aside>
        <h2>发布记录</h2>
        <p v-if="!releases.length">
          发布后可在这里查看进度和下载 H5。保存草稿不生成文件。
        </p>
        <div v-for="r in releases" class="line release">
          <div class="row">
            <b>V{{ r.revision_no }} · {{ labels[r.state] }}</b
            ><small
              >{{ r.completeness === "partial" ? "部分" : "完整" }} · 草稿 v{{
                r.dataset_version
              }}</small
            >
          </div>
          <p>{{ r.note }}</p>
          <p class="warn">{{ r.error }}</p>
          <template v-if="r.state === 'ready'"
            ><small>SHA-256 · {{ r.sha256 }}</small>
            <div class="row">
              <button class="outline" @click="viewing = r.release_id">
                查看 H5
              </button>
              <a :href="'/api/v1/releases/' + r.release_id + '/file'"
                ><Download :size="15" /> 下载 H5</a
              >
            </div></template
          >
          <template v-if="['queued', 'running'].includes(r.state)"
            ><progress :value="r.completed" :max="r.total" /><button
              :disabled="busy || r.cancel"
              @click="action(() => cancel(r))"
            >
              取消发布
            </button></template
          >
        </div>
      </aside>
    </div>
  </main>
</template>
<style scoped>
.datasets {
  max-width: 1360px;
  margin: auto;
  padding: 24px 3%;
}
.workspace {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(270px, 29%);
  gap: 20px;
  align-items: start;
  margin-top: 18px;
}
section,
aside {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  min-width: 0;
  padding: 20px;
  overflow-wrap: anywhere;
}
aside {
  display: grid;
  gap: 12px;
}
.steps {
  display: flex;
  gap: 6px;
  border-bottom: 1px solid var(--line);
  padding-bottom: 16px;
  margin-bottom: 20px;
  flex-wrap: wrap;
}
fieldset {
  border: 0;
  padding: 0;
  margin: 0;
  display: grid;
  min-width: 0;
  gap: 16px;
}
.fields {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(125px, 1fr));
  gap: 14px;
}
.row,
.tick {
  display: flex;
  align-items: center;
  gap: 10px;
  flex-wrap: wrap;
}
.row select {
  width: auto;
  max-width: 100%;
}
.tick input[type="number"] {
  width: 70px;
}
summary,
.tick {
  cursor: pointer;
}
summary,
b,
a {
  color: var(--accent);
}
a {
  text-decoration: none;
  display: inline-flex;
  align-items: center;
  gap: 6px;
  font-weight: 600;
}
.plans {
  overflow: auto;
  max-height: 240px;
}
.line {
  border-top: 1px solid var(--line);
  padding: 10px 0;
}
.release {
  display: grid;
  gap: 8px;
}
h3 {
  font-size: 15px;
  margin: 0;
}
progress {
  accent-color: var(--accent);
  width: 100%;
  height: 8px;
}
.warn {
  color: var(--warm);
}
@media (max-width: 850px) {
  .workspace {
    grid-template-columns: minmax(0, 1fr);
  }
  .steps button {
    font-size: 12px;
    padding: 6px;
  }
  .datasets {
    padding: 12px;
  }
  section,
  aside {
    padding: 12px;
  }
}
</style>
