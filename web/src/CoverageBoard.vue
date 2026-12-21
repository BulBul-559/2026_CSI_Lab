<script setup lang="ts">
import { computed, ref, watch, nextTick, defineAsyncComponent } from "vue";
import {
  ArrowLeft,
  ArrowRight,
  ChevronLeft,
  ChevronRight,
  RefreshCw,
  Route,
  MapPin,
  X,
} from "lucide-vue-next";
import { api, action, busy, type XYZ } from "./api";
import { useSummaryFeed, type PendingReview } from "./useSummaryFeed";
import ReviewReminder from "./ReviewReminder.vue";
import { radio, legLabel, type Preview } from "./joint";
import { directionName, type Direction } from "./planning";
const StationMap = defineAsyncComponent(() => import("./StationMap.vue"));
const props = defineProps<{ jobId: string }>();
const root = "jobs/" + props.jobId,
  key = "coverage-" + props.jobId;
type Task = {
  task_id: string;
  name: string;
  tx_site_id: string;
  tx_code: string;
  direction?: Direction;
  phy: string;
  channel: number;
  plan_version_id: string;
};
type Cell = {
  task_id: string;
  station_id: string;
  ordinal: number;
  plan_version_id: string;
  state: string;
  busy: number;
  passed: number;
  reviews: number;
  last_at: number | null;
  latest_status: string | null;
  latest_id: string | null;
  matched: number | null;
  skip_reason: string;
  recordings: number;
};
type Row = {
  row_key: string;
  tx_site_id: string;
  points: Record<string, { code: string; xyz_m: XYZ }>;
  cells: Record<string, Cell>;
};
type Sheet = {
  job_name: string;
  event_id: number;
  hub_epoch: string;
  tasks: Task[];
  pending: PendingReview | null;
  rows: Row[];
  all: {
    required: number;
    completed: number;
    pending_packages: number;
    gaps: number;
  };
  scope: {
    row_count: number;
    placements: number;
    complete_placements: number;
    units: number;
    complete_units: number;
    gaps: number;
  };
};
const states: Record<string, string> = {
  all: "全部状态",
  gaps: "可补采",
  unvisited: "未到访",
  retry: "待复采",
  pending_review: "待审核",
  completed: "已覆盖",
  skipped: "已跳过",
  busy: "进行中",
};
const status: Record<string, string> = {
  pending_review: "待复核",
  accepted: "通过",
  rejected: "拒收",
  incomplete: "不完整",
  collecting: "采集中",
};
const saved = JSON.parse(sessionStorage.getItem(key) || "{}");
const tx = ref<string>(saved.tx || ""),
  task = ref<string>(saved.task || ""),
  state = ref<string>(saved.state || "all"),
  offset = ref<number>(saved.offset || 0),
  focus = ref<string>(saved.focus || ""),
  map = ref(false),
  grid = ref<HTMLElement>();
const pageSize = 24;
const {
  data: d,
  refresh,
  updating,
  failure,
} = useSummaryFeed<Sheet>(
  () =>
    root +
    "/coverage?state=" +
    state.value +
    "&offset=" +
    offset.value +
    "&limit=" +
    pageSize +
    (tx.value ? "&tx_site_id=" + tx.value : "") +
    (task.value ? "&task_id=" + task.value : ""),
);
const sites = computed(
  () => new Map((d.value?.tasks || []).map((t) => [t.tx_site_id, t.tx_code])),
);
const columns = computed(() =>
  (d.value?.tasks || []).filter(
    (t) =>
      (!tx.value || tx.value === t.tx_site_id) &&
      (!task.value || task.value === t.task_id),
  ),
);
const chosen = ref<Record<string, string>>({}),
  selected = computed(() => Object.keys(chosen.value));
const cellList = computed(
  () => d.value?.rows.flatMap((r) => Object.values(r.cells)) || [],
);
const detail = computed(() =>
  cellList.value.find((c) => c.station_id === focus.value),
);
const point = computed(() =>
  d.value?.rows.find((r) => Object.values(r.cells).includes(detail.value!)),
);
const canAdd = (c: Cell) => !c.busy && ["retry", "unvisited"].includes(c.state);
const current = computed(() => cellList.value.filter(canAdd));
const preview = ref<Preview>(),
  same = ref(false),
  review = ref("each"),
  back = ref<{
    tx: string;
    state: string;
    offset: number;
    focus: string;
    top: number;
    left: number;
    inner: number;
  }>(saved.back);
const scope = computed(() => ({
  task_ids: [...new Set(Object.values(chosen.value))],
  station_ids: selected.value,
  gaps_only: true,
  review: review.value,
  order: "rx",
  setup_note: same.value
    ? "已确认所选配置使用相同实体板卡、天线安装和朝向"
    : null,
}));
watch(scope, () => (preview.value = undefined));
let scroll: number | undefined = saved.top,
  inner: number | undefined = saved.inner,
  left: number | undefined = saved.left;
watch(d, async (sheet) => {
  if (sheet && offset.value >= sheet.scope.row_count && offset.value > 0) {
    offset.value = 0;
    void refresh();
    return;
  }
  if (scroll !== undefined) {
    await nextTick();
    window.scrollTo(0, scroll);
    if (grid.value) grid.value.scrollTo(left || 0, inner || 0);
    scroll = undefined;
  }
});
function change(reset = true) {
  if (reset) offset.value = 0;
  focus.value = "";
  map.value = false;
  void refresh();
}
function reset() {
  tx.value = "";
  task.value = "";
  state.value = "all";
  offset.value = 0;
  change();
}
function page(delta: number) {
  offset.value += delta * pageSize;
  change(false);
}
function toggle(c: Cell) {
  if (chosen.value[c.station_id]) delete chosen.value[c.station_id];
  else if (canAdd(c)) chosen.value[c.station_id] = c.task_id;
}
function inspect(c: Cell) {
  focus.value = c.station_id;
  void nextTick(() =>
    document
      .querySelector(".board .detail")
      ?.scrollIntoView({ block: "nearest" }),
  );
}
function context() {
  return {
    tx: tx.value,
    offset: offset.value,
    state: state.value,
    focus: focus.value,
    top: window.scrollY,
    left: grid.value?.scrollLeft || 0,
    inner: grid.value?.scrollTop || 0,
  };
}
function column(id: string) {
  if (!task.value) back.value = context();
  task.value = id;
  change();
}
function returnToJob() {
  task.value = "";
  const v = back.value;
  if (!v) {
    change();
    return;
  }
  tx.value = v.tx;
  state.value = v.state;
  offset.value = v.offset;
  focus.value = v.focus;
  scroll = v.top;
  left = v.left;
  inner = v.inner;
  map.value = false;
  void refresh();
}
function nav(to: string) {
  sessionStorage.setItem(
    key,
    JSON.stringify({ ...context(), task: task.value, back: back.value }),
  );
  sessionStorage.setItem(
    "field-origin",
    JSON.stringify({ from: location.hash, to: "#" + to }),
  );
  location.hash = to;
}
async function reviewPending(id: string) {
  const pending = (await refresh())?.pending;
  if (pending?.package_id === id)
    nav(
      pending.queue_id
        ? "queue/" + pending.queue_id
        : "station/" + pending.station_id,
    );
}
function leave() {
  sessionStorage.removeItem(key);
  location.hash = "overview";
}
function plan() {
  action(async () => {
    const payload = scope.value;
    const result = await api<Preview>(root + "/queues/preview", payload);
    const actual = new Set(
      result.visits.flatMap((v) => v.lines.map((l) => l.station_id)),
    );
    if (
      actual.size !== payload.station_ids.length ||
      !payload.station_ids.every((id) => actual.has(id))
    ) {
      preview.value = undefined;
      await refresh();
      throw Error("选择的站次已有变化，请清空选择后重新勾选。");
    }
    if (scope.value === payload) preview.value = result;
  });
}
function save() {
  action(async () => {
    if (!preview.value) return;
    const q = await api(root + "/queues", {
      scope: scope.value,
      preview_hash: preview.value.preview_hash,
    });
    nav("queue/" + q.queue_id);
  });
}
function name(c: Cell) {
  return (
    "第 " +
    c.ordinal +
    " 站 · " +
    states[c.state] +
    (c.reviews && c.state === "completed" ? " · 新记录待审" : "") +
    (c.busy ? " · 执行中" : "")
  );
}
</script>
<template>
  <main class="board stack">
    <div class="flow">
      <button class="outline" @click="task ? returnToJob() : leave()">
        <ArrowLeft />{{ task ? "返回 Job" : "总览" }}
      </button>
      <h1>{{ d?.job_name }} · {{ task ? "Task 看板" : "采集覆盖" }}</h1>
      <span class="grow" /><button
        class="outline"
        @click="refresh"
        :disabled="updating"
      >
        <RefreshCw />刷新
      </button>
    </div>
    <div v-if="failure" role="alert" class="fault flow">
      {{ failure }} <button class="outline" @click="reset">重置筛选</button>
    </div>
    <template v-if="d">
      <ReviewReminder
        v-if="d.pending"
        :pending="d.pending"
        :count="d.all.pending_packages"
        :updating="updating"
        scoped-to-job
        @open="reviewPending"
      />
      <section class="paper stack">
        <div class="meters">
          <div>
            <small>配置覆盖</small
            ><b v-if="d.scope.units"
              >{{ d.scope.complete_units }} / {{ d.scope.units }} 格</b
            >
            <b v-else>无必采项</b>
            <progress
              v-if="d.scope.units"
              :value="d.scope.complete_units"
              :max="d.scope.units || 1"
            />
          </div>
          <div>
            <small>完整布置</small
            ><b v-if="d.scope.placements"
              >{{ d.scope.complete_placements }} /
              {{ d.scope.placements }} 行</b
            ><b v-else>暂无布置</b
            ><progress
              v-if="d.scope.placements"
              :value="d.scope.complete_placements"
              :max="d.scope.placements || 1"
            />
          </div>
          <div>
            <small>当前可补采</small><b>{{ d.scope.gaps }} 格</b
            ><small
              >Job 全量 {{ d.all.completed }} / {{ d.all.required }} 格 · 待审
              {{ d.all.pending_packages }} 组</small
            >
          </div>
        </div>
        <div class="flow">
          <label class="row" v-if="!task"
            >BS 基站点<select v-model="tx" @change="change()">
              <option value="">全部</option>
              <option v-for="[id, code] in sites" :value="id" :key="id">
                {{ code }}
              </option>
            </select></label
          >
          <label class="row"
            >包含<select v-model="state" @change="change()">
              <option v-for="(text, id) in states" :key="id" :value="id">
                {{ text }}
              </option>
            </select></label
          >
          <button class="outline" v-if="task" @click="map = !map">
            <MapPin />{{ map ? "收起地图" : "站次地图" }}
          </button>
          <span class="grow" /><small
            >{{ d.scope.row_count }} 行匹配 · 保留原站号</small
          >
          <button
            class="outline"
            @click="current.forEach((c) => (chosen[c.station_id] = c.task_id))"
            :disabled="!current.length || busy || updating"
          >
            选本页可补采格
          </button>
        </div>
        <StationMap
          v-if="map && task && columns[0]"
          :plan-id="columns[0].plan_version_id"
          :station-id="focus"
          :revision="d.event_id"
          planning
          @select="(s) => nav('station/' + s.station_id)"
        />
        <div v-if="!d.scope.units" class="empty">
          {{ d.tasks.length ? "无必采项" : "未发布计划" }}
        </div>
        <div v-else-if="!d.rows.length" class="empty">
          当前筛选范围内没有符合条件的站次。
        </div>
        <div v-else ref="grid" class="scroll" :aria-busy="updating">
          <table>
            <thead>
              <tr>
                <th scope="col">布置 / 角色</th>
                <th scope="col" v-for="t in columns" :key="t.task_id">
                  <button
                    :title="t.name"
                    @click="column(t.task_id)"
                    :disabled="!!task"
                  >
                    {{ t.tx_code }} · CH {{ t.channel
                    }}<small
                      >{{ directionName(t.direction) }} · {{ t.phy }} ·
                      {{ t.name }}</small
                    >
                  </button>
                </th>
                <th v-if="task">历史与最新实录</th>
              </tr>
            </thead>
            <tbody>
              <tr v-for="r in d.rows" :key="r.row_key">
                <th scope="row">
                  <strong>BS {{ sites.get(r.tx_site_id) }}</strong
                  ><small v-for="(p, role) in r.points" :key="role"
                    >UE {{ role }} · {{ p.code }}</small
                  >
                </th>
                <td v-for="t in columns" :key="t.task_id">
                  <div
                    v-if="r.cells[t.task_id]"
                    class="cell"
                    :class="[
                      r.cells[t.task_id].state,
                      { focused: focus === r.cells[t.task_id].station_id },
                    ]"
                  >
                    <label
                      v-if="
                        canAdd(r.cells[t.task_id]) ||
                        chosen[r.cells[t.task_id].station_id]
                      "
                      ><input
                        type="checkbox"
                        :aria-label="
                          '补采 ' +
                          t.name +
                          ' 第 ' +
                          r.cells[t.task_id].ordinal +
                          ' 站'
                        "
                        :checked="!!chosen[r.cells[t.task_id].station_id]"
                        :disabled="busy"
                        @change="toggle(r.cells[t.task_id])"
                    /></label>
                    <button
                      :aria-label="t.name + ' ' + name(r.cells[t.task_id])"
                      @click="inspect(r.cells[t.task_id])"
                    >
                      #{{ r.cells[t.task_id].ordinal }} ·
                      {{ states[r.cells[t.task_id].state] }}
                      <small v-if="r.cells[t.task_id].busy">执行中</small>
                      <small
                        v-if="
                          r.cells[t.task_id].reviews &&
                          r.cells[t.task_id].passed
                        "
                        >新记录待审</small
                      >
                      <small
                        v-else-if="
                          r.cells[t.task_id].passed &&
                          ['rejected', 'incomplete'].includes(
                            r.cells[t.task_id].latest_status || '',
                          )
                        "
                        >最近{{
                          status[r.cells[t.task_id].latest_status!]
                        }}</small
                      >
                    </button>
                  </div>
                  <small v-else>未要求</small>
                </td>
                <td v-if="task && r.cells[task]">
                  <span
                    >通过 {{ r.cells[task].passed }} /
                    {{ r.cells[task].recordings }} 组</span
                  >
                  <small v-if="r.cells[task].last_at"
                    >{{ new Date(r.cells[task].last_at!).toLocaleString() }} ·
                    {{
                      status[r.cells[task].latest_status!] || "已触发"
                    }}</small
                  >
                </td>
              </tr>
            </tbody>
          </table>
        </div>
        <div class="flow">
          <small
            >点击格子查看历史，点列头进入
            Task。状态筛选保留同一行的其他配置。</small
          ><span class="grow" />
          <button
            class="outline"
            aria-label="上一页"
            :disabled="!offset || updating"
            @click="page(-1)"
          >
            <ChevronLeft />
          </button>
          <span
            >{{ Math.floor(offset / pageSize) + 1 }} /
            {{ Math.max(1, Math.ceil(d.scope.row_count / pageSize)) }}</span
          >
          <button
            class="outline"
            aria-label="下一页"
            :disabled="offset + pageSize >= d.scope.row_count || updating"
            @click="page(1)"
          >
            <ChevronRight />
          </button>
        </div>
      </section>
      <section
        v-if="detail && point"
        class="paper detail stack"
        aria-label="站次详情"
      >
        <div class="flow">
          <h2>{{ name(detail) }}</h2>
          <span class="grow" /><button
            class="icon"
            aria-label="关闭站次详情"
            @click="focus = ''"
          >
            <X />
          </button>
        </div>
        <div class="flow">
          <b v-for="(p, r) in point.points" :key="r"
            >UE {{ r }} · {{ p.code }}　{{ p.xyz_m.join(" / ") }} m</b
          >
        </div>
        <small
          >历史通过 {{ detail.passed }} 组 · 待审 {{ detail.reviews }} 组 ·
          {{ detail.skip_reason || "" }}
          <template v-if="detail.latest_id"
            >最新 Package {{ detail.latest_id.slice(-8) }} ·
            {{ status[detail.latest_status!] }} ·
            {{ detail.matched }} 个共同事件</template
          ></small
        >
        <div class="flow">
          <button v-if="canAdd(detail)" class="outline" @click="toggle(detail)">
            {{
              chosen[detail.station_id] ? "移出补采清单" : "加入补采清单"
            }}</button><button
            class="primary"
            @click="nav('station/' + detail.station_id)"
          >
            进入站次与回放<ArrowRight />
          </button>
        </div>
      </section>
      <section v-if="selected.length" class="paper stack selection">
        <div class="flow">
          <strong>已选 {{ selected.length }} 格</strong
          ><button class="link" :disabled="busy" @click="chosen = {}">
            清空
          </button>
          <label class="row"
            ><input
              type="checkbox"
              v-model="same"
            />已确认设备、天线安装和朝向一致</label
          >
          <select v-model="review" aria-label="补采审核方式">
            <option value="each">逐组审核</option>
            <option value="visit">本站集中复核</option>
          </select>
          <span class="grow" /><button
            class="primary"
            @click="plan"
            :disabled="busy || !!failure"
          >
            <Route />预览补采队列
          </button>
        </div>
        <div v-if="preview" class="flow">
          <b>{{ preview.visits.length }} 次到访 · {{ preview.groups }} 组</b>
          <small
            v-for="l in preview.visits[0]?.lines.slice(0, 6)"
            :key="l.station_id + l.leg"
            >{{ legLabel(l.leg) }} · {{ radio(preview.plans[l.task_id]) }} #{{
              l.station_no
            }}</small
          >
          <span class="grow" /><button
            class="primary"
            @click="save"
            :disabled="busy || !!failure"
          >
            创建并查看队列
          </button>
        </div>
      </section>
    </template>
  </main>
</template>
<style scoped>
.board {
  grid-template-columns: minmax(0, 1fr);
  max-width: 1510px;
  margin: auto;
  min-width: 0;
}
.board > * {
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.meters {
  display: grid;
  grid-template-columns: repeat(3, minmax(0, 1fr));
  gap: 24px;
}
.meters b,
small {
  display: block;
}
.meters b {
  font-variant-numeric: tabular-nums;
  font-size: 23px;
  margin: 6px 0;
}
progress {
  width: 100%;
  height: 8px;
  accent-color: var(--action);
}
.scroll {
  max-height: 55vh;
  overflow: auto;
  isolation: isolate;
  border: 1px solid var(--line);
  border-radius: 10px;
  scroll-padding-left: 115px;
}
table {
  width: 100%;
  border-collapse: separate;
  border-spacing: 0;
  text-align: left;
  font-size: 13px;
  font-variant-numeric: tabular-nums;
}
th,
td {
  border-bottom: 1px solid var(--line);
  padding: 5px;
  text-align: left;
  white-space: nowrap;
}
th {
  position: sticky;
  background: var(--soft);
  padding: 8px 12px;
}
thead th {
  top: 0;
  z-index: 2;
}
th:first-child {
  left: 0;
  z-index: 1;
  max-width: 130px;
  overflow: hidden;
  text-overflow: ellipsis;
}
thead th:first-child {
  z-index: 3;
}
th button,
.cell button {
  display: block;
  width: 100%;
  padding: 6px 8px;
  min-height: 44px;
  height: auto;
  font-size: 13px;
  white-space: nowrap;
  color: inherit;
}
th button {
  max-width: 190px;
  text-align: left;
  overflow: hidden;
  text-overflow: ellipsis;
}
th button small {
  max-width: 170px;
  overflow: hidden;
  text-overflow: ellipsis;
}
.cell {
  border-radius: 8px;
  display: flex;
  align-items: center;
  gap: 0;
  background: var(--soft);
  color: var(--ink);
}
.cell label {
  display: grid;
  place-content: center;
  min-width: 44px;
  height: 44px;
  cursor: pointer;
}
.cell.focused {
  outline: 2px solid var(--action);
  outline-offset: 1px;
}
.cell.completed {
  color: var(--success);
  background: var(--success-bg);
}
.cell.pending_review {
  background: var(--warn-bg);
  color: var(--warm);
}
.cell.retry {
  background: var(--bad-bg);
  color: var(--bad);
}
.cell.skipped {
  color: var(--secondary);
  background: var(--page);
}
.detail {
  border-left: 4px solid var(--action);
}
.selection {
  bottom: 8px;
  position: sticky;
  z-index: 5;
  box-shadow: 0 6px 32px #132c5217;
}
@media (max-width: 720px) {
  .meters {
    grid-template-columns: 1fr 1fr;
    gap: 12px;
  }
  .meters div:last-child {
    grid-column: 1/-1;
  }
  .meters b {
    font-size: 19px;
  }
  .board .paper {
    padding: 12px;
  }
  .board h1 {
    font-size: 19px;
  }
  .selection {
    position: static;
  }
  .board button {
    min-height: 44px;
  }
}
</style>
