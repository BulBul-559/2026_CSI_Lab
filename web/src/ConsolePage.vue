<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref } from "vue";
import {
  ArrowLeft,
  ChevronRight,
  ChevronLeft,
  Radio,
  Square,
  Check,
  X,
} from "lucide-vue-next";
import { api, action, busy, error, type Site } from "./api";
import type { Task, Stop, Device, Mode } from "./planning";
import Waves from "./Waves.vue";
import Quality, { type Report } from "./Quality.vue";
import ReviewTools, { type Note } from "./ReviewTools.vue";
const notes = ref<Note[]>([]);
import ProcessPreview from "./ProcessPreview.vue";
const reports = ref<Report[]>([]),
  gaps = ref(0);
import ObserveForm from "./ObserveForm.vue";

const props = defineProps<{ stationId?: string }>();
type Visit = Stop & { tx: Site; task: Task; plan_version_id: string };
type Item = {
  item_id: string;
  role: string;
  record_count: number;
  valid_count: number;
  missing_reason?: string;
};
type Group = {
  package_id: string;
  station_id: string;
  triggered_at: number;
  status: string;
  version: number;
  matched: number;
  target_count: number;
  items: Item[];
  failure: string;
};
type Run = {
  run_id: string;
  state: string;
  station_id: string;
  remaining_ms: number;
  matched: number;
  target_count: number;
  version: number;
  intent: string;
  package_id: string | null;
  items: Item[];
};
type Session = {
  session_id: string;
  task_id?: string;
  state: string;
  version: number;
  generation: number;
  fault?: string;
  config: Mode;
  devices: Record<string, { port: string }>;
};
type NodeInfo = {
  name: string;
  online: boolean;
  revoked_at?: number;
  devices: { port: string }[];
};
type View = {
  session: Session | null;
  active_run: Run | null;
  pending_review: Group[];
  nodes: NodeInfo[];
};
const labels: Record<string, string> = {
  configuring: "配置设备",
  ready: "会话就绪",
  stopping: "正在停发",
  settling: "静置等待",
  arming: "准备接收",
  recording: "正在录制",
  draining: "回传与核对",
  finalizing: "正在封存",
  accepted: "已通过",
  rejected: "已拒收",
  incomplete: "未收全",
  pending_review: "待复核",
  collecting: "采集中",
  interrupted: "录制中断",
  cancelled: "已取消",
  failed: "录制失败",
  completed: "已封存",
};
const devices = ref<Device[]>([]),
  modes = ref<Mode[]>([]),
  station = ref<Visit>(),
  prev = ref<Stop>(),
  next = ref<Stop>();
const view = ref<View>(),
  session = ref<Session>(),
  pending = ref<Group>(),
  online = ref(false),
  run = computed(() => view.value?.active_run);
const history = ref<Group[]>([]),
  group = ref<Group>(),
  evidence = ref<Record<string, string>>({}),
  reason = ref(""),
  note = ref(""),
  cancelReason = ref(""),
  arrival = ref(false);
const stateMessage = ref(""),
  actual = ref<Record<string, string>>({}),
  log = ref<
    {
      review_id: string;
      decision: string;
      reason: string;
      evidence: Record<string, string>;
    }[]
  >([]);
const root = "stations/" + props.stationId;
const activeForTask = computed(
  () =>
    station.value &&
    session.value?.task_id === station.value.task.task_id &&
    session.value.state === "ready",
);
const places = computed(() =>
  station.value
    ? [{ ...station.value.tx, role: "tx" }, ...station.value.rx]
    : [],
);
const latest = computed(() => history.value[0]?.package_id);
const visible = computed(() =>
  group.value
    ? "packages/" + group.value.package_id
    : session.value?.state === "ready"
      ? "sessions/" + session.value.session_id
      : "",
);
let alive = true,
  timer: number,
  lastLease = 0,
  serial = 0,
  seen = "";
function back() {
  location.hash = "";
}
async function selectGroup(id?: string, preserve = false) {
  const n = ++serial;
  if (!id) {
    group.value = undefined;
    return;
  }
  const [g, r, q, a] = await Promise.all([
    api<Group>("packages/" + id),
    api("packages/" + id + "/reviews"),
    api("packages/" + id + "/quality"),
    api("packages/" + id + "/annotations"),
  ]);
  if (n !== serial || !alive) return;
  group.value = g;
  reports.value = q.items;
  gaps.value = q.sequence_gaps;
  log.value = r.items;
  notes.value = a.items;
  if (preserve) return;
  evidence.value = {};
  reason.value = "";
}
async function loadStation(focus = true) {
  const [v, list, requests] = await Promise.all([
    api<Visit>(root),
    api("packages?station_id=" + props.stationId),
    api(root + "/history"),
  ]);
  if (!alive) return;
  station.value = v;
  history.value = list.items.filter((p: Group) => p.status !== "collecting");
  const last = requests.items[0];
  if (last && !last.package_id)
    stateMessage.value =
      labels[last.state] + (last.failure ? " · " + last.failure : "");
  const stops: Stop[] = (
    await api(
      "plans/" +
        v.plan_version_id +
        "/stations?limit=3&cursor=" +
        Math.max(0, v.ordinal - 2),
    )
  ).items;
  prev.value = stops.find((s) => s.ordinal === v.ordinal - 1);
  next.value = stops.find((s) => s.ordinal === v.ordinal + 1);
  if (focus) await selectGroup(latest.value);
}
async function refresh() {
  const snap = await api<View>("snapshot");
  if (!alive) return;
  const old = session.value,
    s = snap.session,
    r = snap.active_run;
  const was = run.value;
  view.value = snap;
  online.value = true;
  if (s) {
    if (old?.session_id !== s.session_id || old?.version !== s.version)
      session.value = await api("sessions/" + s.session_id);
    if (alive && s.state !== "stopping" && Date.now() - lastLease > 4500) {
      await api("sessions/" + s.session_id + "/lease", {
        generation: s.generation,
      });
      lastLease = Date.now();
    }
  } else if (old) {
    session.value = undefined;
    const closed = await api("sessions/" + old.session_id);
    stateMessage.value = closed.fault
      ? "会话异常 · " + closed.fault
      : "设备已停发";
  }
  const id = snap.pending_review[0]?.package_id;
  if (id !== pending.value?.package_id)
    pending.value = id ? await api("packages/" + id) : undefined;
  if (r && r.station_id === props.stationId && r.run_id !== was?.run_id) {
    arrival.value = false;
    stateMessage.value = "";
    await selectGroup();
  }
  if (props.stationId && !r) {
    const last = (await api(root + "/history?limit=1")).items[0];
    const key = [last?.run_id, last?.state, last?.status, id].join("/");
    if (seen !== key) {
      const updated = !!seen;
      seen = key;
      if (updated) {
        arrival.value = false;
        note.value = "";
      }
      await loadStation(updated || !station.value);
    }
  }
}
async function poll() {
  if (!alive) return;
  try {
    if (!busy.value) await refresh();
  } catch (e) {
    online.value = false;
    stateMessage.value = (e as Error).message;
  }
  if (alive) timer = window.setTimeout(poll, run.value ? 360 : 1200);
}
onMounted(async () => {
  try {
    devices.value = (await api("devices")).items;
    modes.value = (await api("capabilities")).modes;
  } catch (e) {
    error.value = (e as Error).message;
  }
  await poll();
});
onUnmounted(() => {
  alive = false;
  clearTimeout(timer);
});
function start(data: object) {
  action(async () => {
    await api("sessions/preflight", data);
    session.value = await api("sessions", data);
    stateMessage.value = "";
    await selectGroup();
    await refresh();
  });
}
function stop() {
  action(async () => {
    const s = session.value!;
    await api(
      "sessions/" + s.session_id + "/stop",
      { generation: s.generation },
      "POST",
      s.version,
    );
    await refresh();
  });
}
function position(role: string) {
  const txt = actual.value[role]?.trim();
  if (!txt) return { source: "planned" };
  const xyz = txt.split(/[，,\s]+/).map(Number);
  if (xyz.length !== 3 || xyz.some((n) => !Number.isFinite(n)))
    throw Error(role + " 请填写三个以空格分隔的坐标");
  return { source: "measured", xyz_m: xyz };
}
function record() {
  action(async () => {
    const s = session.value!,
      v = station.value!;
    const args = {
      plan_version_id: v.plan_version_id,
      session_id: s.session_id,
      generation: s.generation,
      previous_package_id: latest.value || null,
      reason: note.value.trim() || (latest.value ? "原站复采" : "按计划采集"),
      capture: v.task.capture,
      arrival: {
        confirmed: arrival.value,
        tx: position("tx"),
        rx: v.rx.map((r) => ({ role: r.role, ...position(r.role) })),
      },
    };
    await api(root + "/preflight", args);
    await api(root + "/runs", args, "POST", v.version);
    await selectGroup();
    arrival.value = false;
    await refresh();
  });
}
function cancel() {
  action(async () => {
    const r = run.value!;
    await api(
      "runs/" + r.run_id + "/cancel",
      { package_id: r.package_id, reason: cancelReason.value.trim() },
      "POST",
      r.version,
    );
    cancelReason.value = "";
    await refresh();
  });
}
function decide(decision: string) {
  action(async () => {
    const g = group.value!;
    const args = {
      decision,
      prior_review_id: log.value.at(-1)?.review_id || null,
      reason: reason.value.trim(),
      evidence: evidence.value,
      quality_ids: Object.fromEntries(
        reports.value.map((q) => [q.item_id, q.quality_id]),
      ),
    };
    await api("packages/" + g.package_id + "/reviews", args, "POST", g.version);
    await refresh();
    await loadStation(false);
    await selectGroup(g.package_id);
  });
}
</script>
<template>
  <main class="desk">
    <div class="line heading">
      <button class="outline" @click="back"><ArrowLeft />返回</button>
      <h1>{{ stationId ? "现场采集" : "实时观测" }}</h1>
      <span class="grow" />
      <template v-if="station">
        <a v-if="prev" :href="'#station/' + prev.station_id"
          ><ChevronLeft />上一站</a
        >
        <strong>第 {{ station.ordinal }} 站</strong>
        <a v-if="next" :href="'#station/' + next.station_id"
          >下一站<ChevronRight /></a
      ></template>
    </div>
    <div class="line" v-if="view">
      <span
        v-for="n in view.nodes.filter((n) => !n.revoked_at)"
        class="node"
        :class="{ ok: n.online }"
        >{{ n.name }} ·
        {{ n.online ? n.devices.map((d) => d.port).join(" / ") : "离线" }}</span
      >
      <small v-if="!view.nodes.some((n) => n.online)"
        >暂无在线节点，请从右上角身份面板配对采集节点</small
      >
    </div>
    <p v-if="!online || stateMessage" role="status">
      {{ stateMessage || "连接 Hub…" }}
    </p>
    <div class="line warn" v-if="pending && pending.station_id !== stationId">
      有一组录制待复核<a :href="'#station/' + pending.station_id">前往复核 →</a>
    </div>
    <div class="panelBox" v-if="station">
      <div class="line">
        <strong
          >CH {{ station.task.radio.channel }} · {{ station.task.radio.phy }} ·
          {{ station.task.radio.period_us / 1000 }} ms</strong
        >
        <span
          >目标 {{ station.task.capture.target_count }}
          {{ station.rx.length > 1 ? "对" : "包" }} · 静置
          {{ station.task.capture.settle_ms / 1000 }} 秒</span
        >
        <span class="grow" /><strong v-if="station.skip_reason"
          >已跳过 · {{ station.skip_reason }}</strong
        ><span>{{ station.instruction }}</span>
      </div>
      <div class="line">
        <label v-for="p in places" class="position" :key="p.role"
          ><strong
            >{{ p.role === "tx" ? "Tx" : "Rx " + p.role }} ·
            {{ p.code }}</strong
          ><span>{{ p.xyz_m.join(" / ") }} m</span>
          <input
            :aria-label="p.role + ' 实测位置'"
            placeholder="实测 X Y Z，留空用计划值"
            v-model="actual[p.role]"
            @input="arrival = false"
            :disabled="!!run"
          />
        </label>
      </div>
    </div>
    <div v-if="online && !session && !stationId" class="panelBox">
      <ObserveForm :devices="devices" :modes="modes" @start="start" /><small
        >观测不写入正式档案。接收板使用
        USB，离开页面且无其他终端续期时会自动停发。</small
      >
    </div>
    <div v-if="session" class="line panelBox">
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
        class="outline"
        :disabled="!!run || busy || session.state === 'stopping'"
        @click="stop"
      >
        <Square />停止会话
      </button>
    </div>
    <div v-if="run" class="panelBox">
      <div class="line">
        <strong class="stamp">{{ labels[run.state] }}</strong>
        <span v-if="run.state === 'settling'"
          >剩余 {{ (run.remaining_ms / 1000).toFixed(1) }} 秒</span
        >
        <span v-else>有效 {{ run.matched || 0 }} / {{ run.target_count }}</span>
        <span v-for="i in run.items"
          >{{ i.role }} 已入库 {{ i.record_count }} 包</span
        >
        <span class="grow" /><a
          v-if="run.station_id !== stationId"
          :href="'#station/' + run.station_id"
          >进入正在采集的站次 →</a
        >
        <template v-else-if="!run.intent && run.state !== 'finalizing'"
          ><input
            class="short"
            placeholder="取消原因"
            v-model="cancelReason"
          /><button :disabled="busy || !cancelReason.trim()" @click="cancel">
            <X />取消录制
          </button></template
        >
      </div>
      <progress :max="run.target_count" :value="run.matched || 0" />
    </div>
    <div v-else-if="station && !station.skip_reason && online" class="line">
      <button
        v-if="!session"
        class="primary"
        :disabled="busy"
        @click="
          start({
            task_id: station.task.task_id,
            task_version: station.task.version,
          })
        "
      >
        <Radio />连接任务设备
      </button>
      <template v-if="activeForTask && !pending">
        <label class="check"
          ><input
            type="checkbox"
            v-model="arrival"
            :disabled="busy"
          />收发设备已到位，人员已离场</label
        >
        <input class="short" placeholder="录制备注" v-model="note" />
        <button class="primary" :disabled="busy || !arrival" @click="record">
          {{ latest ? "原站复采" : "开始录制" }}
        </button>
      </template>
    </div>
    <section v-if="station && history.length && !run" class="panelBox">
      <div class="line">
        <strong>站次历史</strong>
        <select
          aria-label="切换录制"
          class="short"
          :value="group?.package_id || ''"
          @change="
            (e) =>
              action(() => selectGroup((e.target as HTMLSelectElement).value))
          "
        >
          <option value="">实时窗口</option>
          <option v-for="g in history" :value="g.package_id">
            {{ new Date(g.triggered_at).toLocaleString() }} ·
            {{ labels[g.status] }}
          </option>
        </select>
        <template v-if="group"
          ><b>{{ labels[group.status] }}</b
          ><span
            >共同事件 {{ group.matched }} · 目标 {{ group.target_count }}</span
          ><span>{{ group.failure }}</span></template
        >
      </div>
      <template v-if="group">
        <Quality v-if="reports.length" :reports="reports" :gaps="gaps" />
        <ReviewTools
          :key="group.package_id"
          :group="group"
          :notes="notes"
          :can-evaluate="group.status !== 'incomplete'"
          :reload="() => selectGroup(group?.package_id, true)"
        />
        <ProcessPreview
          v-if="group.status !== 'incomplete'"
          :key="group.package_id"
          :id="group.package_id"
          :total="group.target_count"
        />
        <div class="line">
          <label v-for="i in group.items" :key="i.item_id" class="position">
            {{ i.role }} · 有效 {{ i.valid_count }} / 实收 {{ i.record_count }}
            {{ i.missing_reason }}
            <input
              v-if="group.status !== 'incomplete'"
              v-model.trim="evidence[i.item_id]"
              :placeholder="i.role + ' 路判断依据'"
            />
          </label>
        </div>
        <details v-if="log.length">
          <summary>查看 {{ log.length }} 次审核记录</summary>
          <p v-for="r in log">
            {{ labels[r.decision] }} · {{ r.reason }} ·
            {{ Object.values(r.evidence).join(" / ") }}
          </p>
        </details>
        <div v-if="group.status !== 'incomplete'" class="line">
          <input class="short" placeholder="拒收或修订原因" v-model="reason" />
          <button
            class="outline"
            :disabled="
              busy ||
              !reason.trim() ||
              group.items.some((i) => !evidence[i.item_id])
            "
            @click="decide('rejected')"
          >
            <X />整组拒收
          </button>
          <button
            class="primary"
            :disabled="
              busy ||
              (!!log.length && !reason.trim()) ||
              group.items.some((i) => !evidence[i.item_id])
            "
            @click="decide('accepted')"
          >
            <Check />整组通过
          </button>
        </div>
      </template>
    </section>
    <Waves
      v-if="visible"
      :key="visible"
      :path="visible"
      :total="group?.target_count"
    />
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
  background: white;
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
  border-left: 3px solid #66bab3;
  padding-left: 12px;
  grid-template-columns: auto 1fr;
}
.position span {
  color: #51677b;
  font-weight: 400;
}
.desk .position input {
  grid-column: span 2;
}
.desk .node {
  border-radius: 12px;
  background: #e6ebef;
  color: #546272;
  padding: 3px 11px;
  font-size: 12px;
}
.desk .ok {
  background: #dbefed;
  color: #106861;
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
  background: #fff2da;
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
