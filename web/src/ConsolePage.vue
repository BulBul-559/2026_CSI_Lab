<script setup lang="ts">
import { computed, ref, shallowRef, toRef, watch } from "vue";
import FieldSettings from "./FieldSettings.vue";
import MoveGuide from "./MoveGuide.vue";
import FieldReady from "./FieldReady.vue";
import { directionName } from "./planning";
import { sceneRole, legLabel, openFieldQueue } from "./joint";
import { fieldMode, mapGuide } from "./useFieldPrompts";
import type { Origin } from "./movement";
import {
  ArrowLeft,
  ChevronLeft,
  ChevronRight,
  Activity,
  MapPin,
  ScanLine,
  Radio,
  Square,
  CirclePlay,
  ChevronDown,
  RotateCcw,
  Expand,
  Shrink,
  AlertTriangle,
  CircleCheck,
} from "lucide-vue-next";
import { action, busy, api, backFromField } from "./api";
import { outstanding, useQueueOptions } from "./stationQueue";
import { labels, useFieldConsole, useFieldHandoff } from "./useFieldConsole";
import type { MapStation, PlanCoverage, Progress } from "./mapModel";
import Waves from "./Waves.vue";
import Quality from "./Quality.vue";
import ReviewTools from "./ReviewTools.vue";
import ProcessPreview from "./ProcessPreview.vue";
import StationMap from "./StationMap.vue";
import TaskConnect from "./TaskConnect.vue";
import ObserveForm from "./ObserveForm.vue";
import CaptureProgress from "./CaptureProgress.vue";
import CaptureReview from "./CaptureReview.vue";

const props = defineProps<{ stationId?: string }>();
const {
  devices,
  targets,
  recorded,
  cacheLimit,
  modes,
  station,
  view,
  session,
  managed,
  otherTerminal,
  claim,
  reviewQueue,
  pending,
  online,
  run,
  here,
  promptRun,
  ready,
  history,
  group,
  note,
  arrival,
  stateMessage,
  isFault,
  actual,
  log,
  notes,
  reports,
  continuity,
  gaps,
  activeForTask,
  latest,
  counts,
  cached,
  visible,
  changing,
  mapRevision,
  selectGroup,
  start,
  stop,
  record,
  cancel,
  decide,
} = useFieldConsole(toRef(props, "stationId"));
const needsQueue = computed(
  () => (station.value?.task.radio.direction ?? "DL") !== "DL",
);
const map = mapGuide(),
  preview = ref(false);
watch(preview, () => {
  arrival.value = false;
});
function openQueue() {
  const current = station.value;
  if (!current || !needsQueue.value) return;
  action(() =>
    openFieldQueue(
      current.task.job_id,
      current.task.task_id,
      current.station_id,
      advance.value,
      progress.value[current.ordinal] !== "accepted",
    ),
  );
}
const simple = fieldMode(),
  settings = ref<InstanceType<typeof FieldSettings>>();
const previous = ref<Origin>(),
  nextId = ref("");
function forget() {
  arrival.value = false;
  previous.value = undefined;
  recorded.value = undefined;
}
useFieldHandoff(forget, () => {
  actual.value = {};
  note.value = "";
});
watch(online, (connected) => {
  if (!connected) forget();
});
function proceed(next: MapStation) {
  const s = station.value,
    p = recorded.value;
  previous.value =
    s &&
    p &&
    p.scope === s.plan_version_id &&
    p.ordinal === s.ordinal &&
    p.day === new Date().toDateString() &&
    next.ordinal === p.ordinal + 1 &&
    group.value?.status === "accepted" &&
    group.value?.run_id === p.id
      ? p
      : undefined;
  nextId.value = next.station_id;
  location.hash = "station/" + next.station_id;
}
const places = computed(() =>
  station.value
    ? [{ ...station.value.tx, role: "tx" }, ...station.value.rx]
    : [],
);
const visitState = computed(() => {
  if (here.value) return here.value.state;
  if (station.value?.skip_reason) return "skipped";
  return group.value?.status || history.value[0]?.status || "unvisited";
});
const state = computed(() =>
  visitState.value === "skipped"
    ? "已跳过"
    : labels[visitState.value] || "未采样",
);
const visits = shallowRef<MapStation[]>([]),
  coverage = shallowRef<PlanCoverage>(),
  progress = shallowRef<Progress>({});
function updateProgress(next: Progress, counts: PlanCoverage) {
  progress.value = next;
  coverage.value = counts;
}
const { onlyNew, advance } = useQueueOptions(() => station.value?.task.task_id);
const queue = computed(() =>
  onlyNew.value ? outstanding(visits.value, progress.value) : visits.value,
);
const prevVisit = computed(() =>
  queue.value.filter((s) => s.ordinal < (station.value?.ordinal || 0)).at(-1),
);
const nextVisit = computed(() =>
  queue.value.find((s) => s.ordinal > (station.value?.ordinal || 0)),
);
const queueNote = ref("");
async function accepted() {
  const current = station.value;
  if (current)
    settings.value?.signal("done", group.value?.run_id || current.station_id);
  if (!advance.value || !current) return;
  const patch = await api("plans/" + current.plan_version_id + "/map?after=0");
  if (
    props.stationId !== current.station_id ||
    !patch.active ||
    !patch.progress
  )
    return;
  updateProgress(patch.progress, patch.coverage);
  const next = outstanding(visits.value, progress.value).find(
    (s) => s.ordinal > current.ordinal,
  );
  if (next) proceed(next);
  else queueNote.value = "已接受，后续没有待采站次。";
}
const jumpInput = ref<number>(),
  jumping = ref(false);
const tab = ref<"map" | "csi" | "report">("map"),
  expanded = ref(true);
// Keep an opened recording mounted when moving between its map and reports.
// Unviewed archives and live streams on the map do not need an iframe.
const viewed = ref("");
watch([tab, visible], ([panel, source]) => {
  if (panel === "csi" && source) viewed.value = source;
});
const showingWave = computed(
  () =>
    visible.value &&
    (!props.stationId ||
      tab.value === "csi" ||
      (!!group.value && viewed.value === visible.value)),
);
const stationBar = ref<HTMLElement>();
const blocked = computed(() => busy.value || changing.value || !!here.value);
const otherSession = computed(
  () =>
    !!station.value &&
    !!session.value &&
    session.value.task_id !== station.value.task.task_id,
);
function jump(n?: number) {
  if (blocked.value || !n || !queue.value.some((v) => v.ordinal === n)) return;
  jumping.value = false;
  proceed(visits.value[n - 1]);
}
function tabTo(which: typeof tab.value) {
  tab.value = which;
  expanded.value = true;
  if (stationBar.value?.getBoundingClientRect().top === 0)
    window.scrollTo(0, 0);
}
function choose(id: string) {
  action(async () => {
    await selectGroup(id || undefined);
    if (props.stationId === station.value?.station_id) tabTo("csi");
  });
}
watch(
  () => props.stationId,
  () => {
    preview.value = false;
    if (props.stationId !== nextId.value) previous.value = undefined;
    recorded.value = undefined;
    nextId.value = "";
    queueNote.value = "";
    jumping.value = false;
    tabTo("map");
  },
);
watch(
  () => station.value?.plan_version_id,
  () => {
    visits.value = [];
    progress.value = {};
    coverage.value = undefined;
  },
);
watch(
  () => here.value?.run_id,
  (id) => {
    if (id) tabTo("csi");
  },
);
watch(
  () => group.value?.status,
  (status, previous) => {
    if (status === "pending_review" || status === "incomplete") tabTo("csi");
    // Loading a reviewed archive must not undo a tab choice made while it loaded.
    else if (previous && (status === "accepted" || status === "rejected"))
      tabTo("map");
  },
);
function back() {
  backFromField();
}
</script>
<template>
  <main class="desk" :class="{ field: stationId }">
    <div
      v-if="stationId"
      class="stationBar"
      ref="stationBar"
      role="navigation"
      aria-label="切换站次"
    >
      <button class="outline backButton" aria-label="返回" @click="back">
        <ArrowLeft /><span>返回</span>
      </button>
      <h1>现场采集</h1>
      <template v-if="station">
        <div class="cycling">
          <button
            class="outline"
            aria-label="上一站"
            :disabled="blocked || !prevVisit"
            @click="jump(prevVisit?.ordinal)"
          >
            <ChevronLeft /><span>上一站</span>
          </button>
          <button
            class="ordinal"
            :aria-expanded="jumping"
            :disabled="blocked || !visits.length"
            @click="
              jumpInput = station.ordinal;
              jumping = !jumping;
            "
          >
            <strong>第 {{ station.ordinal }} 站</strong
            ><span v-if="visits.length">{{
              onlyNew ? "待采 " + queue.length : "/ " + visits.length
            }}</span
            ><ChevronDown />
          </button>
          <button
            class="outline"
            aria-label="下一站"
            :disabled="blocked || !nextVisit"
            @click="jump(nextVisit?.ordinal)"
          >
            <span>下一站</span><ChevronRight />
          </button>
          <form
            v-if="jumping"
            @submit.prevent="jump(jumpInput)"
            class="picker"
            @keydown.esc="jumping = false"
          >
            <select
              v-if="onlyNew"
              v-model.number="jumpInput"
              aria-label="跳转站号"
            >
              <option v-for="v in queue" :key="v.station_id" :value="v.ordinal">
                第 {{ v.ordinal }} 站
              </option>
            </select>
            <input
              v-else
              type="number"
              v-model.number="jumpInput"
              aria-label="跳转站号"
              min="1"
              :max="visits.length"
              required
            />
            <button
              class="primary"
              :disabled="!queue.some((v) => v.ordinal === jumpInput)"
            >
              前往
            </button>
            <button type="button" @click="jumping = false">取消</button>
          </form>
        </div>
        <span class="visitStatus" role="status" :class="visitState">{{
          state
        }}</span>
        <div v-if="coverage" class="coverage">
          <template v-if="coverage.required">
            <span
              >已采样 {{ coverage.completed }} /
              {{ coverage.required }} 站</span
            >
            <progress
              aria-label="全计划已采样站次"
              :max="coverage.required"
              :value="coverage.completed"
            />
          </template>
          <span v-else>无必采项</span>
        </div>
      </template>
      <span class="grow" />
      <template v-if="session">
        <span class="stationLink"><Radio />{{ labels[session.state] }}</span>
        <button
          v-if="!managed && !otherTerminal"
          class="outline stop"
          :disabled="!!run || busy || session.state === 'stopping'"
          @click="stop"
        >
          <Square />停止会话
        </button>
      </template>
    </div>
    <div v-else class="line heading">
      <button class="outline" @click="back"><ArrowLeft />返回</button>
      <h1>实时观测</h1>
    </div>
    <p
      v-if="!station && (!online || stateMessage)"
      role="status"
      class="connectionNote"
    >
      {{ stateMessage || "连接 Hub…" }}
    </p>
    <div v-if="view?.session?.queue_id" class="line warn" role="status">
      联合队列正在使用设备，当前页面只读。
      <a :href="'#queue/' + view.session.queue_id">查看队列进度 →</a>
    </div>
    <div
      v-else-if="view?.session?.device_check_id"
      class="line warn"
      role="status"
    >
      正在试发自检，设备将由自检流程释放。
      <a href="#manage">查看设备 →</a>
    </div>
    <div v-else-if="reviewQueue" class="line warn" role="status">
      联合队列有待复核的录制。
      <a :href="'#queue/' + reviewQueue">前往队列复核 →</a>
    </div>
    <div
      class="line warn"
      v-else-if="pending && pending.station_id !== stationId"
    >
      有一组录制待复核<a :href="'#station/' + pending.station_id">前往复核 →</a>
    </div>
    <div v-if="otherTerminal" role="status" class="line warn">
      <Radio :size="18" />
      <span v-if="run">其他终端正在采集，本机只读。请等本组结束后再接手。</span>
      <span v-else
        >其他终端已连接设备。本机可查看和复核，接手后需重新确认到位。</span
      >
      <button
        v-if="!run && session?.state === 'ready'"
        class="outline"
        :disabled="busy || !online"
        @click="claim"
      >
        在本机接手
      </button>
    </div>
    <div v-if="run && !here && !managed" class="line warn">
      {{ labels[run.state]
      }}<a :href="'#station/' + run.station_id">进入正在采集的站次 →</a>
    </div>

    <template v-if="!stationId">
      <div class="line" v-if="view">
        <span
          v-for="n in view.nodes.filter((n) => !n.revoked_at)"
          class="node"
          :class="{ ok: n.online }"
          >{{ n.name }} ·
          {{
            n.online ? n.devices.map((d) => d.port).join(" / ") : "离线"
          }}</span
        >
        <small v-if="!view.nodes.some((n) => n.online)"
          >暂无在线节点，请在管理页检查采集节点</small
        >
      </div>
      <div
        v-if="online && !session && !reviewQueue && !stationId"
        class="panelBox"
      >
        <ObserveForm :devices="devices" :modes="modes" @start="start" /><small
          >观测不写入正式档案。接收板使用
          USB，离开页面且无其他终端续期时会自动停发。</small
        >
      </div>
      <div v-if="session && !managed" class="line panelBox">
        <Radio :size="18" /><strong>{{ labels[session.state] }}</strong>
        <span
          >CH {{ session.config.channel }} · {{ session.config.phy }} ·
          {{ session.config.period_us / 1000 }} ms</span
        >
        <span v-for="(d, k) in session.devices">{{ k }} · {{ d.port }}</span
        ><span class="grow" />
        <span v-if="station && session.task_id !== station.task.task_id"
          >请先停止其他会话</span
        >
        <button
          v-if="!otherTerminal"
          class="outline"
          :disabled="!!run || busy || session.state === 'stopping'"
          @click="stop"
        >
          <Square />停止会话
        </button>
      </div>
      <Waves v-if="visible" :key="visible" :path="visible" />
    </template>

    <template v-else-if="station">
      <FieldSettings
        ref="settings"
        v-model:simple="simple"
        v-model:map="map"
        v-model:advance="advance"
        v-model:only-new="onlyNew"
        :scope="station.station_id"
        :owned="!!promptRun"
        :run="promptRun"
        :lost="!online"
        :fault="isFault ? stateMessage : undefined"
      />
      <div class="fieldBody" :class="{ simple }" :aria-busy="changing">
        <section class="stage" v-show="!simple || !!here || !pending">
          <div v-if="!simple" class="switcher">
            <div role="group" aria-label="现场视图" class="views">
              <button :aria-pressed="tab === 'map'" @click="tabTo('map')">
                <MapPin />{{ map ? "地图" : "位置" }}
              </button>
              <button :aria-pressed="tab === 'csi'" @click="tabTo('csi')">
                <Activity />CSI 波形
              </button>
              <button
                v-if="group"
                :aria-pressed="tab === 'report'"
                @click="tabTo('report')"
              >
                <ScanLine />质检详情
              </button>
            </div>
            <select
              v-if="history.length && !run"
              aria-label="切换录制"
              :value="group?.package_id || ''"
              :disabled="busy || changing"
              @change="choose(($event.target as HTMLSelectElement).value)"
            >
              <option value="">实时窗口</option>
              <option
                v-for="(g, index) in history"
                :key="g.package_id"
                :value="g.package_id"
              >
                {{ index === 0 ? "最新" : "历史" }} ·
                {{
                  new Date(g.triggered_at).toLocaleString("zh-CN", {
                    month: "2-digit",
                    day: "2-digit",
                    hour: "2-digit",
                    minute: "2-digit",
                    second: "2-digit",
                    hour12: false,
                  })
                }}
                ·
                {{ legLabel(g.leg) }} · {{ labels[g.status] }}
              </option>
            </select>
          </div>

          <CaptureProgress
            v-if="here"
            :key="here.run_id"
            :run="here"
            :cached="cached"
            :read-only="managed || otherTerminal"
            @cancel="cancel"
          />
          <StationMap
            v-show="map && (simple ? !here && !pending : tab === 'map')"
            guide
            :compact="simple"
            :hidden-guide="!map || (!simple && tab !== 'map')"
            :previous="previous"
            :targets="targets"
            :selection-locked="blocked"
            @preview="preview = $event"
            :key="station.plan_version_id"
            :plan-id="station.plan_version_id"
            :station-id="station.station_id"
            :queue="onlyNew ? queue : undefined"
            :running-id="run?.station_id"
            :actual="actual"
            :revision="mapRevision"
            @layout="visits = $event"
            @progress="updateProgress"
          />
          <MoveGuide
            v-if="
              !here &&
              !pending &&
              (simple || (tab === 'map' && (!map || previous))) &&
              !preview
            "
            :points="targets"
            :previous="previous"
          />
          <template v-if="tab === 'csi' && !simple">
            <div v-if="!visible" class="panelBox placeholder">
              <Activity />
              <strong>{{
                group
                  ? "没有可回放的有效包"
                  : cached.length
                    ? "无线缓存，封存后回放"
                    : "等待 CSI"
              }}</strong>
              <p v-if="!group && !session">
                连接任务设备后，可查看 USB 接收板的实时波形。
              </p>
              <p v-else-if="!here && !group && cached.length">
                缓存数据在录制结束后回传。
              </p>
            </div>
            <button
              v-else
              class="link enlarge"
              :aria-expanded="expanded"
              @click="expanded = !expanded"
            >
              <Shrink v-if="expanded" /><Expand v-else />{{
                expanded ? "收起波形" : "展开全部波形"
              }}
            </button>
          </template>
          <div
            v-if="!simple && showingWave"
            v-show="tab === 'csi'"
            class="signal"
            :class="{ expanded }"
          >
            <Waves
              :key="visible"
              :path="visible"
              field
              :mixed="cached.length > 0 && !group"
              :total="counts?.replay"
              :unit="
                group?.status === 'incomplete'
                  ? '个事件'
                  : counts?.paired
                    ? '对'
                    : '包'
              "
              :incomplete="group?.status === 'incomplete'"
            />
          </div>
          <section
            v-if="!simple && group && tab === 'report'"
            class="panelBox report"
            :key="group.package_id"
          >
            <Quality
              v-if="reports.length"
              :reports="reports"
              :gaps="gaps"
              :continuity="continuity"
            />
            <small v-if="counts?.extra"
              >按发射顺序取前 {{ counts.target }}
              {{
                counts.paired ? "对同包" : "个有效包"
              }}。冗余数据保留在原始记录中，质检与回放使用正式窗口。</small
            >
            <ReviewTools
              v-if="!managed && !reviewQueue"
              :group="group"
              :notes="notes"
              :can-evaluate="group.status !== 'incomplete'"
              :reload="() => selectGroup(group?.package_id)"
            />
            <ProcessPreview
              v-if="group.status !== 'incomplete'"
              :id="group.package_id"
              :total="group.target_count"
            />
            <details v-if="log.length">
              <summary>查看 {{ log.length }} 次审核记录</summary>
              <p v-for="r in log" :key="r.review_id">
                {{ labels[r.decision] }} · {{ r.reason }} ·
                {{ Object.values(r.evidence).join(" / ") }}
              </p>
            </details>
          </section>
        </section>

        <aside class="side" :inert="changing || !online">
          <div v-if="simple && !here && group" class="panelBox">
            <b>{{ station.job_name }} · {{ station.task.name }}</b>

            <button
              class="outline"
              @click="
                simple = false;
                tabTo('csi');
              "
            >
              查看波形与报告
            </button>
          </div>
          <CaptureReview
            v-if="group && !here"
            :key="group.package_id"
            class="panelBox"
            :disabled="!ready || !!run || managed || !!reviewQueue"
            :group="group"
            :reports="reports"
            :gaps="gaps"
            :continuity="continuity"
            @detail="
              simple = false;
              tabTo('report');
            "
            @decide="decide($event, accepted)"
          />
          <div class="panelBox stationPanel">
            <small class="jobSummary"
              >{{ station.job_name }} · {{ station.task.name }} ·
              {{ directionName(station.task.radio.direction) }}</small
            >
            <div class="config">
              <b
                >CH {{ station.task.radio.channel }} ·
                {{ station.task.radio.phy }} ·
                {{ station.task.radio.period_us / 1000 }} ms</b
              >
              <span
                >目标 {{ station.task.capture.target_count }}
                {{ needsQueue ? "包/组" : station.rx.length > 1 ? "对" : "包" }}
                · 静置 {{ station.task.capture.settle_ms / 1000 }} 秒</span
              >
            </div>
            <strong v-if="station.skip_reason"
              >已跳过 · {{ station.skip_reason }}</strong
            >
            <p v-if="station.instruction">{{ station.instruction }}</p>
            <div v-if="!simple" class="coordinates">
              <div v-for="p in places" :key="p.role">
                <strong :class="{ tx: p.role === 'tx' }"
                  >{{ sceneRole(p.role) }} · {{ p.code }}</strong
                >
                <span
                  >{{
                    actual[p.role]?.trim()
                      ? "实测 " + actual[p.role]
                      : p.xyz_m.join(" / ")
                  }}
                  m</span
                >
              </div>
            </div>
            <details :key="station.station_id">
              <summary>实测位置与备注</summary>
              <label v-for="p in places" class="measure" :key="p.role"
                >{{ sceneRole(p.role) }}
                <input
                  :aria-label="p.role + ' 实测位置'"
                  placeholder="实测 X Y Z，留空用计划值"
                  v-model="actual[p.role]"
                  @input="arrival = false"
                  :disabled="!!run || busy"
                />
              </label>
              <input
                class="memo"
                aria-label="录制备注"
                maxlength="160"
                placeholder="录制备注"
                v-model="note"
                :disabled="!!run || busy"
              />
            </details>
            <div
              v-if="stateMessage || !online"
              class="deviceNotice"
              :class="{ fault: isFault }"
              :role="isFault ? 'alert' : 'status'"
            >
              <AlertTriangle v-if="isFault" /><CircleCheck v-else />
              <div>
                <b>{{
                  !online
                    ? "Hub 连接中断"
                    : isFault
                      ? "设备或采集异常"
                      : "连接状态"
                }}</b><br />{{ stateMessage || "正在重新连接…" }}
              </div>
            </div>
            <div v-if="queueNote" role="status" class="deviceNotice">
              <CircleCheck />{{ queueNote }}
            </div>
            <template
              v-if="
                !run &&
                !station.skip_reason &&
                online &&
                !managed &&
                !otherTerminal &&
                !reviewQueue
              "
            >
              <div class="warn" v-if="needsQueue">
                <p>
                  上行与双向任务请通过联合队列逐组采集。这里可查看本站录制。
                </p>
                <button
                  class="outline"
                  :disabled="blocked || !!session || !!pending || preview"
                  @click="openQueue"
                >
                  转到队列采集本站
                </button>
              </div>
              <TaskConnect
                v-else-if="!session"
                :task="station.task"
                :cache-limit="cacheLimit"
                @start="start"
              />
              <div
                class="startAction"
                v-if="!needsQueue && activeForTask && !pending"
              >
                <FieldReady
                  class="arrival"
                  v-model="arrival"
                  :disabled="blocked || !ready || preview"
                />
                <button
                  class="primary launchCapture"
                  :disabled="busy || !arrival || !ready || preview"
                  @click="record"
                >
                  <RotateCcw v-if="latest" /><CirclePlay v-else />{{
                    latest ? "原站复采" : "开始录制"
                  }}
                </button>
              </div>
              <button
                v-if="
                  pending?.station_id === stationId &&
                  pending?.package_id !== group?.package_id
                "
                class="outline"
                @click="choose(pending!.package_id)"
              >
                返回待复核记录
              </button>
              <p v-if="otherSession">请先停止其他会话</p>
            </template>
            <details v-if="view">
              <summary>
                设备与连接 · {{ session ? labels[session.state] : "未连接" }}
              </summary>
              <div class="sockets">
                <span v-for="(d, k) in session?.devices" :key="k"
                  >{{ k }} · {{ d.port }}</span
                >
                <span
                  v-for="n in view.nodes.filter((n) => !n.revoked_at)"
                  class="node"
                  :key="n.name"
                  :class="{ ok: n.online }"
                  >{{ n.name }} ·
                  {{
                    n.online
                      ? n.devices.map((d) => d.port).join(" / ") || "无设备"
                      : "离线"
                  }}</span
                >
                <small v-if="!view.nodes.some((n) => n.online)"
                  >暂无在线节点，请在管理页检查采集节点</small
                >
              </div>
            </details>
          </div>
        </aside>
      </div>
    </template>
  </main>
</template>
<style>
.desk {
  max-width: 1550px;
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 15px;
  padding: 26px 4%;
}
.desk .line {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
.desk form.line {
  align-items: flex-end;
}
.desk .panelBox {
  display: grid;
  gap: 14px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 18px;
}
.desk .line.panelBox {
  display: flex;
}
.desk .short {
  width: auto;
  max-width: 100%;
  flex: 0 1 260px;
}
.desk .position {
  flex: 1 1 215px;
  border-left: 3px solid var(--selection-edge);
  padding-left: 12px;
  grid-template-columns: auto 1fr;
}
.position span {
  color: var(--secondary);
  font-weight: 400;
}
.desk .position input {
  grid-column: span 2;
}
.desk .receipt {
  min-width: 0;
  grid-template-columns: auto minmax(0, 1fr);
  overflow-wrap: anywhere;
}
.receipt span {
  font-size: 13px;
}
.desk .node {
  border-radius: 12px;
  background: var(--bad-bg);
  color: var(--bad);
  padding: 3px 11px;
  font-size: 12px;
}
.desk .node.ok {
  background: var(--success-bg);
  color: var(--success);
}
.desk a {
  color: var(--accent);
  font-weight: 600;
  display: inline-flex;
  align-items: center;
}
.desk a svg {
  width: 16px;
  height: 16px;
}
.desk .check {
  display: flex;
  align-items: center;
}
.desk progress {
  width: 100%;
  accent-color: var(--accent);
}
.desk .warn {
  background: var(--warn-bg);
  color: var(--warm);
  padding: 12px;
  border-radius: 8px;
}
@media (max-width: 650px) {
  .desk {
    padding: 16px 10px;
    gap: 10px;
  }
  .desk .panelBox {
    padding: 12px;
  }
  .desk h1 {
    font-size: 20px;
  }
  .desk .line {
    gap: 8px;
  }
  .desk .short {
    flex: 1 1 160px;
  }
}
</style>

<style scoped>
.desk.field {
  max-width: 1620px;
  padding: 0 clamp(16px, 3.6vw, 54px) 28px;
  gap: 16px;
  --toolbar: 78px;
}
.stationBar,
.stationLink,
.cycling,
.switcher,
.views,
.coordinates > div,
.picker,
.config,
.sockets {
  display: flex;
  align-items: center;
  gap: 10px;
}
.stationBar {
  position: sticky;
  top: 0;
  z-index: 20;
  gap: 16px;
  min-height: var(--toolbar);
  background: var(--page);
  border-bottom: 1px solid var(--line);
}
.stationBar h1 {
  font-size: 21px;
}
.stationLink {
  color: var(--accent);
  font-weight: 600;
  gap: 6px;
}
.stationLink svg {
  width: 17px;
}
.cycling {
  position: relative;
  padding-left: 16px;
  border-left: 1px solid var(--line);
  gap: 6px;
  font-variant-numeric: tabular-nums;
}
.cycling button {
  height: 42px;
  font-size: 15px;
}
.ordinal span {
  color: var(--secondary);
  font-size: 14px;
}
.picker {
  top: calc(100% + 5px);
  position: absolute;
  left: 50%;
  transform: translateX(-50%);
  padding: 12px;
  width: 250px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  box-shadow: 0 10px 24px #12263b20;
}
.visitStatus {
  color: var(--accent);
  background: var(--shade);
  border-radius: 18px;
  padding: 4px 12px;
  font-size: 14px;
  font-weight: 600;
}
.visitStatus.unvisited,
.visitStatus.skipped,
.visitStatus.cancelled {
  background: var(--soft);
  color: var(--secondary);
}
.visitStatus.accepted {
  background: var(--success-bg);
  color: var(--success);
}
.visitStatus.pending_review {
  background: var(--warn-bg);
  color: var(--warm);
}
.visitStatus.rejected,
.visitStatus.incomplete,
.visitStatus.failed,
.visitStatus.interrupted {
  background: var(--bad-bg);
  color: var(--bad);
}
.coverage {
  display: grid;
  gap: 3px;
  font-size: 13px;
  font-weight: 500;
  color: var(--secondary);
}
.coverage progress {
  height: 7px;
  width: 144px;
}
.connectionNote {
  color: var(--secondary);
}
.fieldBody {
  display: grid;
  align-items: start;
  grid-template-columns: minmax(0, 1fr) clamp(325px, 27vw, 380px);
  gap: 16px;
}
.fieldBody[aria-busy="true"] {
  cursor: progress;
}
.fieldBody.simple {
  grid-template-columns: minmax(0, 1fr);
  margin-inline: auto;
  width: min(100%, 900px);
}
.simple .side {
  position: static;
  max-height: none;
  overflow: visible;
}
.jobSummary {
  order: -4;
}
.simple .stage {
  gap: 8px;
}
.fieldBody .stage :deep(.guide) {
  padding: 8px 10px;
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 10px;
}

.fieldBody.simple :deep(.stationMap .viewport) {
  height: clamp(185px, 27svh, 355px);
  border-top: 0;
}
.fieldBody.simple :deep(.stationMap .mapNav) {
  padding-block: 3px;
}
.fieldBody.simple :deep(.stationMap .stationKey) {
  font-size: 12px;
}
.simple :deep(button),
.simple :deep(label),
.simple :deep(summary) {
  min-width: 44px;
  min-height: 44px;
}
.startAction {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 8px;
}
.simple .stationPanel .startAction {
  grid-template-columns: 1.15fr 1fr;
}
.simple .stationPanel .launchCapture {
  position: sticky;
  bottom: 10px;
  min-height: 50px;
  z-index: 2;
}
.stage,
.side {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  align-content: start;
  gap: 12px;
  min-width: 0;
}
.side {
  position: sticky;
  top: calc(var(--toolbar) + 10px);
  max-height: calc(100dvh - var(--toolbar) - 22px);
  overflow-y: auto;
}
.switcher {
  justify-content: space-between;
  flex-wrap: wrap;
}
.views {
  gap: 2px;
  background: var(--soft);
  border-radius: 10px;
  padding: 4px;
}
.views button {
  line-height: 1.35;
  color: var(--secondary);
  padding: 9px 15px;
}
.views button[aria-pressed="true"] {
  background: var(--shade);
  color: var(--accent);
  box-shadow: inset 0 0 0 1px var(--selection-edge);
}
.switcher select {
  width: auto;
  max-width: 100%;
  font-size: 13px;
  padding: 8px;
}
.field :deep(.stationMap .viewport) {
  height: clamp(312px, calc(100dvh - 369px), 710px);
}
.field :deep(.stationMap .stationKey) {
  font-size: 13px;
}
.field :deep(.stationMap .mapNav) {
  font-size: 14px;
}
.side .panelBox {
  padding: 16px;
  min-width: 0;
  overflow-wrap: anywhere;
}
.stationPanel {
  gap: 13px;
}
.config {
  font-variant-numeric: tabular-nums;
  flex-wrap: wrap;
  gap: 3px 8px;
}
.config b {
  font-size: 16px;
}
.config span {
  font-size: 13px;
  color: var(--secondary);
}
.coordinates {
  display: grid;
  gap: 8px;
  padding: 12px 0;
  border-block: 1px solid var(--line);
}
.coordinates > div {
  justify-content: space-between;
  flex-wrap: wrap;
  gap: 4px;
}
.coordinates strong {
  color: var(--map-rx);
}
.coordinates .tx {
  color: var(--map-tx);
}
.coordinates span {
  font-size: 13px;
  font-variant-numeric: tabular-nums;
  color: var(--secondary);
}
summary {
  cursor: pointer;
  color: var(--secondary);
  font-size: 13px;
  font-weight: 600;
}
.measure {
  display: flex;
  align-items: center;
  margin-top: 8px;
}
.measure input {
  flex: 1;
}
.memo,
.sockets {
  margin-top: 8px;
}
.sockets {
  align-items: start;
  flex-wrap: wrap;
  gap: 6px;
}
.launchCapture,
.side :deep(.task-connect .primary) {
  width: 100%;
  min-height: 46px;
  font-size: 16px;
}
.side :deep(.task-connect) {
  min-width: 0;
}
.enlarge {
  justify-self: end;
  font-size: 13px;
}
.signal {
  min-width: 0;
  border-radius: 12px;
}
.signal:not(.expanded) {
  overflow-y: auto;
  max-height: max(320px, calc(100dvh - 250px));
}
.recording ~ .signal:not(.expanded) {
  max-height: max(240px, calc(100dvh - 400px));
}
.signal:not(.expanded) :deep(.waves .tools) {
  position: sticky;
  top: 0;
  z-index: 1;
  background: var(--panel);
  padding-block: 5px;
}
.placeholder {
  align-content: center;
  justify-items: center;
  min-height: 280px;
  color: var(--ink);
  background: var(--soft);
}
.placeholder svg {
  width: 40px;
  height: 40px;
  color: var(--accent);
}
.placeholder p {
  color: var(--secondary);
  text-align: center;
}
.report {
  min-width: 0;
  overflow-wrap: anywhere;
  grid-template-columns: minmax(0, 1fr);
}
@media (max-width: 1200px) {
  .stationBar {
    gap: 10px;
  }
  .stationBar h1,
  .backButton span,
  .stationLink {
    display: none;
  }
}
@media (max-width: 950px) {
  .desk.field {
    padding-inline: 14px;
  }
  .fieldBody {
    gap: 12px;
    grid-template-columns: minmax(0, 1fr) 306px;
  }
  .cycling {
    padding: 0;
    border: 0;
  }
  .cycling button,
  .views button {
    padding-inline: 7px;
  }
  .coverage progress {
    width: 110px;
  }
}
@media (max-width: 800px) {
  .desk.field {
    --toolbar: 60px;
    gap: 10px;
    padding-inline: 10px;
  }
  .fieldBody {
    gap: 8px;
    grid-template-columns: minmax(0, 1fr);
  }
  .side {
    position: static;
    overflow-y: visible;
    max-height: none;
  }
  .side .panelBox {
    padding: 10px;
  }
  .side:has(.review) .stationPanel {
    order: -1;
  }
  .side:has(.review .decision) .stationPanel {
    order: 1;
  }
  .side .stationPanel {
    gap: 7px;
  }
  .simple .stationPanel .startAction {
    order: -5;
  }
  .simple .stationPanel .deviceNotice {
    order: -6;
  }
  .stationPanel .config {
    order: -3;
  }
  .stationPanel .coordinates {
    order: -1;
  }
  .stationPanel .startAction {
    grid-template-columns: 1.15fr 1fr;
  }
  .stationPanel .launchCapture {
    padding-inline: 6px;
    font-size: 14px;
  }
  .stationPanel .startAction,
  .stationPanel :deep(.task-connect) {
    order: -2;
  }
  .stationPanel :deep(.task-connect > .primary:enabled) {
    order: -1;
  }
  .stationPanel .deviceNotice {
    order: -3;
  }
  .config b {
    font-size: 14px;
  }
  .config span {
    font-size: 12px;
  }
  .coordinates {
    gap: 4px;
    padding-block: 8px;
  }
  .coordinates span {
    font-size: 12px;
  }
  .measure input,
  .memo {
    font-size: 16px;
  }
  .stationBar {
    flex-wrap: wrap;
    padding-block: 7px;
    gap: 6px;
  }
  .stationBar .stop,
  .backButton {
    padding: 7px;
  }
  .ordinal {
    gap: 4px;
  }
  .stationBar .visitStatus {
    font-size: 12px;
    padding: 4px 9px;
  }
  .coverage {
    font-size: 12px;
  }
  .stage {
    gap: 6px;
  }
  .field :deep(.stationMap .viewport) {
    height: clamp(186px, 27svh, 310px);
  }
  .field :deep(.stationMap .stationKey),
  .field :deep(.stationMap .mapNav) {
    font-size: 12px;
  }
  .signal:not(.expanded) {
    /* Keep one complete spectrum and its axis visible above the review. */
    max-height: clamp(372px, 44svh, 460px);
  }
  .recording ~ .signal:not(.expanded) {
    max-height: clamp(320px, 52svh, 530px);
  }
  .placeholder {
    min-height: 180px;
  }
}
@media (max-width: 665px) {
  .stationBar .cycling button {
    min-width: 44px;
    min-height: 44px;
    padding-inline: 6px;
  }
  .cycling .outline span,
  .views button svg {
    display: none;
  }
  .cycling {
    gap: 2px;
  }
  .views {
    gap: 1px;
  }
  .views button {
    font-size: 13px;
  }
  .switcher select {
    flex: 1 1 78px;
    padding-inline: 4px;
  }
  .stationBar .coverage {
    order: 1;
    display: flex;
    align-items: center;
    gap: 8px;
    flex-basis: 100%;
  }
  .coverage progress {
    flex: 1;
  }
  .stationBar .stop {
    font-size: 12px;
  }
  .stationBar .stop svg {
    display: none;
  }
  .views button {
    padding-inline: 8px;
  }
}
@media (max-width: 405px) {
  .stationBar {
    gap: 4px;
  }
  .stationBar .backButton {
    padding-inline: 5px;
  }
  .ordinal span {
    display: none;
  }
  .stationBar .visitStatus {
    padding-inline: 6px;
  }
  .stationBar .cycling button {
    font-size: 14px;
  }
  .views button {
    padding-inline: 5px;
  }
}
</style>
