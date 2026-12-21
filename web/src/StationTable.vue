<script setup lang="ts">
import { ref, computed, onMounted, shallowRef, watch } from "vue";
import { outstanding, useQueueOptions } from "./stationQueue";
import { inspect, paths, states, useInventory } from "./devices";
import {
  Download,
  Radio,
  ScanLine,
  ArrowDownUp,
  SlidersHorizontal,
} from "lucide-vue-next";
import { api, action, busy, error, allPages } from "./api";
import { openFieldQueue } from "./joint";
import {
  legs,
  directionName,
  type Task,
  type Plan,
  type Stop,
  type Device,
} from "./planning";
import StationMap from "./StationMap.vue";
import {
  statuses,
  statusTextColor,
  type Progress,
  type MapStation,
} from "./mapModel";
const props = defineProps<{
  task: Task;
  jobId: string;
  devices: Device[];
  refresh: () => Promise<void>;
}>();
const root = "tasks/" + props.task.task_id + "/";
const { data: inventory } = useInventory();
const queued = computed(() => (props.task.radio.direction || "DL") !== "DL");
const stages = computed(() =>
  legs(props.task.radio, props.task.radio.direction),
);
const connections = computed(() =>
  stages.value.map((leg) => inspect(leg, inventory.value)),
);
function connection(id: string) {
  const link = connections.value
    .flatMap((v) => [v.links.get(id)])
    .find(Boolean);
  if (link)
    return (
      link.node_name +
      " · " +
      (link.path === "usb" ? link.port : paths[link.path]) +
      (link.state === "unverified" ? "（待核验）" : "")
    );
  const board = inventory.value?.devices.find((d) => d.device_id === id);
  return board && ["offline", "conflict"].includes(board.state)
    ? states[board.state]
    : "连接时匹配";
}
const plans = ref<Plan[]>([]),
  plan = ref<Plan>(),
  visits = ref<Stop[]>([]),
  more = ref(false),
  offset = ref(0);
const active = computed(
  () =>
    !!plan.value &&
    plan.value.plan_version_id === props.task.active_plan_version_id,
);
const layout = shallowRef<MapStation[]>([]);
const txCode = ref("");
const { onlyNew, advance } = useQueueOptions(() => props.task.task_id);
const remaining = computed(() => outstanding(layout.value, status.value));
const filtered = computed(() => active.value && onlyNew.value);
const sequence = computed(() =>
  filtered.value ? remaining.value : layout.value,
);
const progressPercent = computed(() =>
  count.value?.required
    ? Math.round((count.value.completed * 100) / count.value.required)
    : 0,
);
function startField() {
  const first = remaining.value[0];
  if (!active.value || !first) return;
  if (queued.value) startQueue();
  else location.hash = "station/" + first.station_id;
}
function startQueue(station?: Stop) {
  action(() =>
    openFieldQueue(
      props.jobId,
      props.task.task_id,
      station?.station_id,
      advance.value,
      !station || status.value[station.ordinal] !== "accepted",
    ),
  );
}
const reason = ref(""),
  target = ref<Stop>(),
  focused = ref(""),
  status = ref<Progress>({}),
  revision = ref(0),
  change = ref(""),
  reverse = ref(false);
const count = ref<{
  required: number;
  skipped: number;
  unvisited: number;
  completed: number;
  retry: number;
  pending_review: number;
}>();
const label = (id: string) =>
  props.devices.find((d) => d.device_id === id)?.label;
const route = (p: Plan) => "plans/" + p.plan_version_id + "/stations";
let serial = 0;
async function pageAt(cursor: number, focus?: string) {
  const p = plan.value!,
    request = ++serial;
  const q = filtered.value
    ? sequence.value.slice(cursor, cursor + 30)
    : undefined;
  const result =
    q?.length === 0
      ? { items: [], has_more: false }
      : await api(
          route(p) +
            "?limit=30" +
            (q
              ? q.map((v) => "&ordinal=" + v.ordinal).join("")
              : "&cursor=" + cursor),
        );
  if (request !== serial) return;
  visits.value = result.items;
  more.value = q ? cursor + 30 < sequence.value.length : result.has_more;
  offset.value = cursor;
  focused.value =
    focus && result.items.some((v: Stop) => v.station_id === focus)
      ? focus
      : visits.value[0]?.station_id || "";
}
watch([filtered, layout, status], ([filter], prev) => {
  if (!plan.value) return;
  if (filter || prev[0]) {
    const cursor =
      filter === prev[0]
        ? Math.min(
            offset.value,
            30 * Math.floor(Math.max(0, sequence.value.length - 1) / 30),
          )
        : 0;
    void pageAt(cursor, focused.value).catch((e) => (error.value = e.message));
  }
});
async function load(p: Plan, cursor = 0, focus?: string) {
  if (plan.value?.plan_version_id !== p.plan_version_id) {
    status.value = {};
    layout.value = [];
    count.value = undefined;
    txCode.value = "";
  }
  plan.value = p;
  await pageAt(cursor, focus);
  revision.value++;
  target.value = undefined;
  reason.value = "";
  reverse.value = false;
  if (active.value)
    count.value = await api("coverage?task_id=" + props.task.task_id);
}
async function updateProgress(next: Progress) {
  status.value = next;
  const id = plan.value?.plan_version_id;
  if (active.value && count.value) {
    try {
      const result = await api("coverage?task_id=" + props.task.task_id);
      if (id === plan.value?.plan_version_id) count.value = result;
    } catch (e) {
      error.value = (e as Error).message;
    }
  }
}
function selectOnMap(s: MapStation) {
  if (busy.value) return;
  const cursor =
    30 *
    Math.floor(
      sequence.value.findIndex((v) => v.station_id === s.station_id) / 30,
    );
  if (cursor !== offset.value) {
    action(() => pageAt(cursor, s.station_id));
  } else {
    focused.value = s.station_id;
  }
}
async function init() {
  plans.value = (await api(root + "plans")).items;
  await load(plans.value[0]);
}
onMounted(() => init().catch((e) => (error.value = e.message)));
function publish() {
  action(async () => {
    const { plan_version_id, base_plan_version_id, preview_hash } = plan.value!;
    await api(
      root + "publish-plan",
      { plan_version_id, base_plan_version_id, preview_hash },
      "POST",
      props.task.version,
    );
    await props.refresh();
  });
}
function mark() {
  action(async () => {
    const s = target.value!;
    await api(
      "stations/" + s.station_id + (s.skip_reason ? "/resume" : "/skip"),
      { reason: reason.value, plan_version_id: plan.value!.plan_version_id },
      "POST",
      s.version,
    );
    await load(plan.value!, offset.value, s.station_id);
  });
}
function revise() {
  action(async () => {
    const old = await allPages<Stop>(route(plan.value!));
    const stations = old.reverse().map((v) => ({
      station_id: v.station_id,
      instruction: v.instruction,
      required: v.required,
      rx: v.rx.map(({ role, location_id, orientation, note }) => ({
        role,
        location_id,
        orientation,
        note,
      })),
    }));
    await api(
      root + "plans",
      {
        base_plan_version_id: plan.value!.plan_version_id,
        reason: change.value,
        stations,
        plan_input: { order: "reverse" },
      },
      "POST",
      props.task.version,
    );
    await props.refresh();
  });
}
</script>
<template>
  <section class="paper stack" v-if="plan">
    <div class="flow">
      <h2>站次清单</h2>
      <span class="grow" />
      <select
        aria-label="计划版本"
        class="compact"
        :value="plan.plan_version_id"
        :disabled="busy"
        @change="
          (e) =>
            action(() =>
              load(plans[(e.target as HTMLSelectElement).selectedIndex]),
            )
        "
      >
        <option
          v-for="p in plans"
          :key="p.plan_version_id"
          :value="p.plan_version_id"
        >
          V{{ p.revision_no }} ·
          {{
            p.state === "draft"
              ? "草稿"
              : p.plan_version_id === task.active_plan_version_id
                ? "执行中版本"
                : "历史"
          }}
        </option>
      </select>
      <a :href="'/api/v1/' + route(plan) + '.csv'" download
        ><Download /> 导出 CSV</a
      >
    </div>
    <div class="setup">
      <div>
        <h3><Radio />收发配置 · {{ directionName(task.radio.direction) }}</h3>
        <div class="equipment">
          <b>BS</b
          ><strong>{{ label(task.radio.tx_device_id) }} · {{ txCode }}</strong
          ><span>{{ connection(task.radio.tx_device_id) }}</span>
        </div>
        <div class="equipment" v-for="r in task.radio.rx" :key="r.role">
          <b>UE {{ r.role }}</b
          ><strong>{{ label(r.device_id) }}</strong
          ><span
            >{{ r.movement === "fixed" ? "固定" : "移动" }} ·
            {{ r.purpose === "target" ? "目标" : "参考" }} ·
            {{ connection(r.device_id) }}</span
          >
        </div>
      </div>
      <div>
        <h3><SlidersHorizontal />采样配置</h3>
        <div class="param">
          <span>信道</span
          ><strong
            >CH {{ task.radio.channel }} · {{ task.radio.phy }} ·
            {{ task.radio.bandwidth_hz / 1e6 }} MHz</strong
          >
        </div>
        <div class="param">
          <span>发包</span
          ><strong
            >{{ task.radio.period_us / 1000 }} ms · LTF
            {{ task.radio.ltf === "auto" ? "自动" : task.radio.ltf }}</strong
          >
        </div>
        <div class="param">
          <span>每组</span
          ><strong
            >{{ task.capture.target_count }}
            {{ task.radio.rx.length > 1 && !queued ? "对" : "包" }} · 静置
            {{ task.capture.settle_ms / 1000 }} s</strong
          >
        </div>
      </div>
    </div>
    <div class="flow" v-if="queued">
      <b>每站 {{ stages.length }} 组</b>
      <span v-for="(leg, i) in stages" :key="leg.label" class="stamp"
        >{{ i + 1 }} · {{ leg.label }}</span
      >
      <small>按序回传，逐组复核。开始现场采集时只安排缺失和待复采组。</small>
    </div>
    <p v-if="plan.reason !== 'initial'">{{ plan.reason }}</p>
    <div class="execution" v-if="active && count">
      <div v-if="count.required" class="flow">
        <b>采样进度</b
        ><strong class="stamp"
          >{{ count.completed }} / {{ count.required }} 站</strong
        ><span class="grow" /><b>{{ progressPercent }}%</b>
      </div>
      <strong v-else>无必采项</strong>
      <progress
        v-if="count.required"
        aria-label="计划采样进度"
        :max="count.required || 1"
        :value="count.completed"
      />
      <small
        >未到访 {{ count.unvisited }}　跳过 {{ count.skipped }}　待审
        {{ count.pending_review }}　待复采 {{ count.retry }}</small
      >
      <div class="flow options">
        <label class="inline" title="仅保留未到访和待复采的必采站次"
          ><input type="checkbox" v-model="onlyNew" />仅显示未采集<span
            v-if="onlyNew"
            >（{{ remaining.length }} 站）</span
          ></label
        >
        <label class="inline"
          ><input
            type="checkbox"
            v-model="advance"
          />接受后自动切换下一站</label
        >
        <span class="grow" />
        <button
          class="primary"
          :disabled="busy || !remaining.length"
          @click="startField"
        >
          <ScanLine />开始现场采集
        </button>
        <button class="outline" :disabled="busy" @click="reverse = !reverse">
          <ArrowDownUp />反转站次顺序
        </button>
      </div>
      <small v-if="layout.length && !remaining.length"
        >没有未到访或待复采的站次。{{
          onlyNew ? "关闭筛选可查看全部记录。" : ""
        }}</small
      >
    </div>
    <template v-if="plan.state === 'draft'">
      <button
        v-if="plan.base_plan_version_id === task.active_plan_version_id"
        class="primary"
        :disabled="busy"
        @click="publish"
      >
        发布此计划
      </button>
      <p v-else>此草稿的基础版本已过期。</p>
    </template>
    <form v-if="reverse" class="flow" @submit.prevent="revise">
      <label>变更原因<input v-model.trim="change" required /></label
      ><button class="outline" :disabled="busy || !change">创建逆序草稿</button>
    </form>
    <StationMap
      :key="plan.plan_version_id"
      :plan-id="plan.plan_version_id"
      :station-id="focused"
      :revision="revision"
      planning
      :selection-locked="busy"
      @select="selectOnMap"
      :queue="filtered ? sequence : undefined"
      @transmitter="txCode = $event"
      @layout="layout = $event"
      @progress="updateProgress"
    />
    <div
      class="flow lined visit"
      v-for="v in visits"
      :key="v.station_id"
      :class="{ focused: focused === v.station_id }"
    >
      <button
        type="button"
        class="outline"
        :class="{ on: focused === v.station_id }"
        :disabled="busy"
        :aria-pressed="focused === v.station_id"
        :title="'在地图上查看第 ' + v.ordinal + ' 站'"
        @click="focused = v.station_id"
      >
        #{{ v.ordinal }}
      </button>
      <small
        :style="{ color: statusTextColor(status[v.ordinal] || 'unvisited') }"
        >{{ statuses[status[v.ordinal] || "unvisited"].title }}</small
      >
      <div v-for="p in v.rx" :key="p.role">
        <b>UE {{ p.role }} · {{ p.code }}</b
        ><br /><small>{{ p.xyz_m.join(" / ") }} m</small>
      </div>
      <p>{{ v.instruction }} {{ v.skip_reason }}</p>
      <span class="grow" />
      <button
        v-if="
          active &&
          !v.skip_reason &&
          queued &&
          !['pending', 'running'].includes(status[v.ordinal] || '')
        "
        :disabled="busy"
        class="link"
        @click="startQueue(v)"
      >
        {{ status[v.ordinal] === "accepted" ? "复采本站" : "进入采集" }}
      </button>
      <a
        v-if="
          active &&
          !v.skip_reason &&
          (!queued || (status[v.ordinal] && status[v.ordinal] !== 'unvisited'))
        "
        class="launch"
        :href="'#station/' + v.station_id"
        >{{ queued ? "查看记录" : "进入采集" }}</a
      >
      <button
        v-if="active"
        class="link"
        :disabled="busy"
        @click="
          target = v;
          reason = '';
        "
      >
        {{ v.skip_reason ? "恢复" : "跳过" }}
      </button>
      <form v-if="target === v" class="flow" @submit.prevent="mark">
        <input
          class="compact"
          v-model.trim="reason"
          placeholder="填写原因"
          required
        /><button type="button" @click="target = undefined">取消</button
        ><button class="primary" :disabled="busy || !reason">确认</button>
      </form>
    </div>
    <div class="flow" v-if="offset || more">
      <button
        :disabled="busy || !offset"
        @click="action(() => pageAt(offset - 30))"
      >
        上一页</button
      >{{ offset / 30 + 1
      }}<button
        :disabled="busy || !more"
        @click="action(() => pageAt(offset + 30))"
      >
        下一页
      </button>
    </div>
  </section>
</template>
<style scoped>
.setup {
  display: grid;
  grid-template-columns: 1.12fr 1fr;
  gap: 20px;
  background: var(--soft);
  padding: 14px 16px;
  border-radius: 10px;
}
.setup h3 {
  display: flex;
  align-items: center;
  gap: 8px;
  margin: 0 0 9px;
  font-size: 14px;
}
.setup svg {
  width: 17px;
  height: 17px;
  color: var(--accent);
}
.setup > div + div {
  border-left: 1px solid var(--line);
  padding-left: 20px;
}
.equipment,
.param {
  display: flex;
  align-items: baseline;
  gap: 5px 10px;
  flex-wrap: wrap;
  font-size: 13px;
  padding: 3px 0;
}
.setup span {
  color: var(--muted);
}
.equipment b {
  min-width: 38px;
  color: var(--accent);
  font-size: 12px;
}
.param span {
  min-width: 38px;
}
.execution {
  display: grid;
  gap: 8px;
}
.execution progress {
  width: 100%;
  height: 8px;
}
.options {
  margin-top: 6px;
}
.options label {
  cursor: pointer;
}
@media (max-width: 880px) {
  .setup {
    grid-template-columns: 1fr;
    gap: 12px;
  }
  .setup > div + div {
    padding: 12px 0 0;
    border-left: 0;
    border-top: 1px solid var(--line);
  }
  .options .grow {
    display: none;
  }
}

.planning .visit {
  padding: 12px;
  gap: 10px 15px;
}
.visit.focused {
  background: var(--shade);
  border-radius: 8px;
  box-shadow: inset 3px 0 0 var(--accent);
}
.visit.focused button.on {
  color: var(--accent);
  border-color: var(--selection-edge);
}
</style>
