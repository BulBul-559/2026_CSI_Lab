<script setup lang="ts">
import CalibrationCard from "./CalibrationCard.vue";
import { computed, ref, onMounted, onUnmounted, shallowRef, watch } from "vue";
import {
  ArrowLeft,
  ArrowDown,
  ArrowUp,
  GripVertical,
  MapPin,
  Play,
  Pause,
  ClipboardCheck,
  RefreshCw,
  Activity,
  ChevronRight,
  Trash2,
} from "lucide-vue-next";
import { api, action, error, busy, requestId, type XYZ } from "./api";
import {
  radio,
  sceneRole,
  legLabel,
  label,
  titles,
  type Queue,
  type Point,
  type Visit,
  type Line,
} from "./joint";
import {
  useFieldHandoff,
  type Group,
  type Decision,
  type Run,
} from "./useFieldConsole";
import Quality, { type Report } from "./Quality.vue";
import CaptureReview from "./CaptureReview.vue";
import WindowContinuity, { type Continuity } from "./WindowContinuity.vue";
import CaptureProgress from "./CaptureProgress.vue";
import FieldSettings from "./FieldSettings.vue";
import MoveGuide from "./MoveGuide.vue";
import FieldReady from "./FieldReady.vue";
import VisitMap from "./VisitMap.vue";
import { mapGuide, fieldMode } from "./useFieldPrompts";
import { origin, type Origin } from "./movement";
import { useQueueOptions } from "./stationQueue";
import Waves from "./Waves.vue";
const props = defineProps<{ queueId: string; direct?: boolean }>(),
  emit = defineEmits<{ exit: [] }>();
const root = "queues/" + props.queueId,
  token = requestId();
const map = mapGuide(),
  preview = ref(false);
const simple = fieldMode(),
  settings = ref<InstanceType<typeof FieldSettings>>();
const { advance, onlyNew } = useQueueOptions(() => props.queueId);
const placed = shallowRef<Origin>(),
  previous = shallowRef<Origin>();
const activeLine = ref(""),
  paths = ref<Record<string, { path: string; port: string }>>({});
const lostConnection = () => {
  placed.value = previous.value = undefined;
  clearInspection();
};
type Check = {
  visit_id: string;
  can_start: boolean;
  fingerprint: string;
  lines: {
    line_id: string;
    can_start: boolean;
    items: { name: string; state: string; reason: string }[];
    paths: Record<string, { port: string; path: string }>;
    differences: {
      role: string;
      field: string;
      actual: string;
      expected: string;
    }[];
  }[];
};
type RecordView = {
  g: Group;
  reports: Report[];
  gaps: number;
  continuity?: Continuity | null;
};
const q = shallowRef<Queue>(),
  visitId = ref(""),
  scan = ref<Check>(),
  mine = ref(false),
  lost = ref(""),
  run = ref<Run>(),
  confirm = ref(false),
  accept = ref(false);
const positions = ref<Record<string, XYZ>>({}),
  override = ref<Record<string, boolean>>({}),
  reason = ref("");
const actual = computed(() =>
  Object.fromEntries(
    Object.keys(override.value)
      .filter((k) => override.value[k])
      .map((k) => [k, positions.value[k].join(" ")]),
  ),
);
watch([visitId, map], () => {
  preview.value = false;
});
watch(preview, () => {
  confirm.value = false;
});
const records = shallowRef<Record<string, RecordView>>({}),
  readingReview = ref(false),
  reviewError = ref(""),
  selected = ref<string[]>([]),
  show = ref(""),
  report = ref(false);
const visit = computed(() =>
  q.value?.visits.find((v) => v.visit_id === visitId.value),
);
const activeIndex = computed(
  () =>
    visit.value?.lines.findIndex((l) => l.line_id === activeLine.value) ?? -1,
);
const active = computed(() => visit.value?.lines[activeIndex.value]);
const cached = computed(() =>
  Object.keys(paths.value).filter((k) => paths.value[k].path === "cache"),
);
const finished = computed(() =>
  visit.value?.lines.every((l) => l.state === "accepted"),
);
const next = computed(() =>
  q.value?.visits.find((v) => v.visit_id === q.value?.next_visit_id),
);
function forward() {
  const v = next.value,
    p = placed.value;
  if (!v || q.value?.held || busy.value || lost.value) return;
  previous.value =
    finished.value &&
    p &&
    p.id === visitId.value &&
    p.ordinal + 1 === v.ordinal &&
    p.day === new Date().toDateString()
      ? p
      : undefined;
  placed.value = undefined;
  choose(v.visit_id);
}
const current = computed(() => records.value[show.value]);
const editable = computed(
  () => q.value && !q.value.held && !busy.value && !lost.value,
);
const canReview = computed(
  () =>
    !!q.value &&
    !lost.value &&
    !readingReview.value &&
    !reviewError.value &&
    (!q.value.held ||
      (mine.value && q.value.state === "review" && !q.value.stop_requested)),
);
const pending = computed(
  () =>
    visit.value?.lines.filter((l) => l.state === "review" && l.package_id) ||
    [],
);
const changes = computed(
  () => scan.value?.lines.flatMap((l) => l.differences) || [],
);
function airRole(leg: string | undefined, key: string) {
  if (!leg?.startsWith("UL:")) return sceneRole(key);
  return key === "tx" ? "UE " + leg.slice(3) : "BS";
}
function unit(l: Line) {
  return !l.leg?.startsWith("UL:") &&
    (visit.value?.setup.points.length || 0) > 2
    ? "对"
    : "包";
}
const pathSummary = computed(() => {
  const names = new Set<string>();
  for (const item of scan.value?.lines || []) {
    const leg = visit.value?.lines.find((l) => l.line_id === item.line_id)?.leg;
    for (const [r, b] of Object.entries(item.paths || {}))
      names.add(airRole(leg, r) + " · " + b.port);
  }
  return Array.from(names).join("　");
});
let timer = 0,
  alive = true,
  sequence = 0,
  inspection = 0,
  reviewRequest = 0,
  last = 0;
function clearInspection() {
  inspection++;
  confirm.value = false;
  accept.value = false;
  scan.value = undefined;
}
function reset() {
  clearInspection();
  selected.value = [];
  positions.value = {};
  override.value = {};
  show.value = "";
  report.value = false;
  reason.value = "";
  for (const p of visit.value?.setup.points || [])
    positions.value[p.role] = [...p.xyz_m];
}
async function loadRecords(ids: string[]) {
  const fresh: Record<string, RecordView> = {};
  await Promise.all(
    ids.map(async (id) => {
      const url = "packages/" + id;
      const [g, quality] = await Promise.all([
        api<Group>(url),
        api(url + "/quality"),
      ]);
      fresh[id] = {
        g,
        reports: quality.items,
        gaps: quality.sequence_gaps,
        continuity: quality.window_continuity,
      };
    }),
  );
  return fresh;
}
async function loadPending() {
  const request = ++reviewRequest;
  const ids = pending.value.map((l) => l.package_id!);
  readingReview.value = ids.length > 0;
  if (!ids.length) return;
  try {
    const fresh = await loadRecords(ids);
    if (!alive || request !== reviewRequest) return;
    records.value = { ...records.value, ...fresh };
    reviewError.value = "";
    if (q.value?.review === "each") show.value = ids[0];
  } catch (e) {
    if (alive && request === reviewRequest)
      reviewError.value = (e as Error).message;
  } finally {
    if (request === reviewRequest) readingReview.value = false;
  }
}
function choose(id: string) {
  visitId.value = id;
  reset();
  reviewError.value = "";
  // Slow quality reads must not block queue lease renewals or status polls.
  void loadPending();
}
async function refresh(focus = false) {
  const seq = ++sequence;
  const data = await api<Queue>(root);
  if (!alive || seq !== sequence) return;
  const after = data.visits.find((v) => v.visit_id === data.active_visit);
  if (data.state === "faulted" && data.fault && mine.value) {
    const failed = after?.lines.find((l) => l.state === "failed");
    if (failed?.run_state !== "cancelled")
      settings.value?.signal(
        "fault",
        failed?.run_id || data.queue_id + data.version,
      );
  }
  // /status only includes an active attempt. A completed attempt that fell
  // between polls is still visible on its original line in the new snapshot.
  if (
    mine.value &&
    !lost.value &&
    data.held &&
    data.active_visit === placed.value?.id
  ) {
    const before = visit.value;
    if (before && before.visit_id === after?.visit_id) {
      const previous = new Map(before.lines.map((l) => [l.line_id, l]));
      for (const line of after.lines) {
        const old = previous.get(line.line_id);
        if (
          old &&
          line.state === "review" &&
          line.run_state === "completed" &&
          line.package_id &&
          line.run_id &&
          (old.state !== "review" || old.run_id !== line.run_id)
        )
          settings.value?.sealed(line.run_id);
      }
    }
  }
  if (data.fault || (data.held && !mine.value)) lostConnection();
  q.value = data;
  if (!data.held) mine.value = false;
  const id =
    (data.held ? data.active_visit : null) ||
    (focus ? data.next_visit_id : null) ||
    visitId.value ||
    data.active_visit ||
    data.next_visit_id ||
    data.visits[0].visit_id;
  if (id !== visitId.value) previous.value = undefined;
  choose(id);
}
async function tick() {
  try {
    if (mine.value && Date.now() - last > 4500) {
      await api(root + "/lease", { token });
      last = Date.now();
    }
    const state = await api(root + "/status");
    if (!alive) return;
    activeLine.value = state.active_line || "";
    paths.value = state.paths || {};
    run.value = state.run;
    if (!busy.value) {
      if (q.value?.version !== state.version) await refresh();
      else if (reviewError.value && !readingReview.value) void loadPending();
    }
    lost.value = "";
  } catch (e) {
    lostConnection();
    if (!lost.value && mine.value)
      settings.value?.signal("fault", run.value?.run_id || visitId.value);
    lost.value = (e as Error).message;
    if (mine.value && Date.now() - last > 17000) mine.value = false;
  } finally {
    if (alive) timer = window.setTimeout(tick, q.value?.held ? 800 : 2500);
  }
}
useFieldHandoff(lostConnection, () => {
  // A new operator cannot renew, pause or review under the previous token.
  mine.value = false;
  reset();
});
onMounted(async () => {
  try {
    await refresh(true);
  } catch (e) {
    error.value = (e as Error).message;
  }
  if (alive) void tick();
});
onUnmounted(() => {
  alive = false;
  sequence++;
  clearTimeout(timer);
});
function inspect(ready = false) {
  action(async () => {
    clearInspection();
    const current = inspection;
    const result = await api<Check>(root + "/inspect");
    if (!alive || current !== inspection || document.hidden || lost.value)
      return;
    if (result.visit_id !== visitId.value) {
      await refresh(true);
      throw Error("待采站已变化，请重新核验。");
    }
    scan.value = result;
    if (ready && result.can_start && !changes.value.length && !preview.value)
      confirm.value = true;
    if (!result.can_start) settings.value?.signal("fault", result.fingerprint);
  });
}
function setReady(value: boolean) {
  if (value && !scan.value?.can_start) inspect(true);
  else confirm.value = value;
}
function arrival(p: Point) {
  return {
    ...(override.value[p.role]
      ? { source: "measured", xyz_m: positions.value[p.role] }
      : { source: "planned" }),
    note: reason.value,
  };
}
function begin() {
  action(async () => {
    const v = visit.value,
      ck = scan.value;
    if (
      !v ||
      !ck?.can_start ||
      !confirm.value ||
      preview.value ||
      v.visit_id !== ck.visit_id ||
      document.hidden ||
      lost.value ||
      (changes.value.length && !accept.value)
    )
      return;
    const [tx, ...rx] = v.setup.points;
    const snapshot = origin(
      v.visit_id,
      props.queueId,
      v.ordinal,
      v.setup.points,
      Object.fromEntries(
        v.setup.points
          .filter((p) => override.value[p.role])
          .map((p) => [p.role, positions.value[p.role]]),
      ),
    );
    const data = {
      token,
      visit_id: v.visit_id,
      fingerprint: ck.fingerprint,
      accept_differences: accept.value,
      arrival: {
        confirmed: true,
        tx: arrival(tx),
        rx: rx.map((p) => ({ role: p.role, ...arrival(p) })),
      },
    };
    clearInspection();
    const current = inspection;
    await api(root + "/start", data, "POST", q.value!.version);
    mine.value = true;
    placed.value =
      document.hidden || current !== inspection ? undefined : snapshot;
    previous.value = undefined;
    last = Date.now();
    await refresh();
  });
}
function pause() {
  action(async () => {
    lostConnection();
    await api(root + "/pause", { token });
    await refresh();
  });
}
function cancel(reason: string) {
  action(async () => {
    const r = run.value;
    if (!r || !mine.value || lost.value || active.value?.run_id !== r.run_id)
      return;
    lostConnection();
    run.value = await api(
      "runs/" + r.run_id + "/cancel",
      { package_id: r.package_id, reason, token },
      "POST",
      r.version,
    );
    await refresh();
  });
}
function open(line: Line) {
  action(async () => {
    const id = line.package_id!;
    if (show.value === id) {
      show.value = "";
      return;
    }
    const selectedVisit = visit.value;
    const fresh = await loadRecords([id]);
    if (!alive || selectedVisit !== visit.value) return;
    records.value = { ...records.value, ...fresh };
    show.value = id;
    report.value = false;
  });
}
function submit(ids: string[], decision?: Decision) {
  action(async () => {
    if (!ids.length || !canReview.value) return;
    const items = ids.map((id) => {
      const { g, reports } = records.value[id];
      const quality_ids = Object.fromEntries(
        reports.map((r) => [r.item_id, r.quality_id]),
      );
      const item = { version: g.version, package_id: id, quality_ids };
      if (decision) return { ...item, ...decision };
      const evidence = Object.fromEntries(
        reports.map((r) => [r.item_id, metric(r)]),
      );
      return { ...item, decision: "accepted", evidence };
    });
    await api(
      root + "/reviews",
      {
        visit_id: visitId.value,
        selected: items,
        token: mine.value ? token : undefined,
      },
      "POST",
      q.value!.version,
    );
    const currentVisit = visitId.value;
    await refresh();
    if (
      !alive ||
      !finished.value ||
      visitId.value !== currentVisit ||
      q.value?.held
    )
      return;
    settings.value?.signal("done", currentVisit);
    if (advance.value && next.value) {
      const p = placed.value;
      previous.value =
        p &&
        p.id === currentVisit &&
        p.ordinal + 1 === next.value.ordinal &&
        p.day === new Date().toDateString()
          ? p
          : undefined;
      placed.value = undefined;
      choose(next.value.visit_id);
    }
  });
}
function metric(r: Report) {
  const m = r.metrics;
  return m.reason || !m.correlation
    ? ""
    : r.role +
        " · P05 " +
        m.correlation.p05.toFixed(4) +
        " · CRC " +
        (m.end?.crc_errors ?? "未知") +
        " · 丢弃 " +
        (m.end?.drops ?? "未知");
}
function eligible(l: Line) {
  const rec = records.value[l.package_id!];
  return (
    rec &&
    rec.g.status === "pending_review" &&
    rec.g.version === l.package_version &&
    rec.reports.length === rec.g.items.length &&
    rec.reports.every((r) => !!metric(r))
  );
}
// When a station spans DL and several UL transmissions, move its lines as a unit.
const blocks = computed(() => {
  const groups = new Map<string, Line[]>();
  for (const line of visit.value?.lines || []) {
    const block = groups.get(line.station_id) ?? [];
    block.push(line);
    groups.set(line.station_id, block);
  }
  return Array.from(groups.values());
});
function blockIndex(line: Line) {
  return blocks.value.findIndex((b) => b[0].station_id === line.station_id);
}
function canMove(index: number) {
  return (
    !simple.value &&
    editable.value &&
    blocks.value[index]?.every((l) => !l.attempts)
  );
}
const dragging = ref<{ id: string; index: number }>();
function move(id: string, from: number, to: number) {
  if (!editable.value || from === to || from < 0 || to < 0) return;
  action(async () => {
    const list = q.value!.visits.map((v) => v.lines.map((l) => l.line_id));
    function shift<T>(a: T[]) {
      a.splice(to, 0, ...a.splice(from, 1));
    }
    if (id) {
      if (id !== visitId.value || !canMove(from) || !canMove(to)) return;
      const groups = [...blocks.value];
      const before = groups.map((b) => b[0].station_id);
      shift(groups);
      if (
        groups.some(
          (b, i) => b.some((l) => l.attempts) && b[0].station_id !== before[i],
        )
      )
        return;
      list[q.value!.visits.findIndex((v) => v.visit_id === id)] = groups
        .flat()
        .map((l) => l.line_id);
    } else {
      if (to >= list.length || from >= list.length) return;
      shift(list);
    }
    await api(root + "/reorder", { visits: list }, "POST", q.value!.version);
    lostConnection();
    await refresh();
  });
}
function drop(id: string, index: number) {
  if (dragging.value?.id === id) move(id, dragging.value.index, index);
  dragging.value = undefined;
}
function discard() {
  if (
    !window.confirm(
      "移除此队列和尝试关联？已有的 Package、Item、审核和原始信号将保留。",
    )
  )
    return;
  action(async () => {
    await api(root + "/discard", { confirmed: true }, "POST", q.value!.version);
    emit("exit");
  });
}
const page = ref(0);
const visibleVisits = computed(
  () =>
    q.value?.visits.filter(
      (v) => !onlyNew.value || v.lines.some((l) => l.state !== "accepted"),
    ) || [],
);
watch(onlyNew, () => (page.value = 0));
watch(
  visibleVisits,
  (list) =>
    (page.value = Math.max(
      0,
      Math.min(page.value, Math.ceil(list.length / 12) - 1),
    )),
);
const route = computed(() =>
  visibleVisits.value.slice(page.value * 12, page.value * 12 + 12),
);
const frozen = (v: Visit) =>
  simple.value ||
  onlyNew.value ||
  !editable.value ||
  v.lines.some((l) => l.attempts > 0);
function groupStatus(l: Line) {
  const state =
    l.run_id && l.run_id === run.value?.run_id ? run.value?.state : l.state;
  return titles[state || l.state] || l.state;
}
</script>
<template>
  <div v-if="q && visit" class="stack console" :class="{ simple }">
    <div class="flow">
      <button class="outline" @click="emit('exit')" :disabled="mine || busy">
        <ArrowLeft />{{ direct ? "返回" : "队列列表" }}
      </button>
      <h2>
        {{ q.job_name }} · {{ titles[q.state] }} ·
        {{ q.review === "each" ? "逐组审核" : "本站集中复核" }}
      </h2>
      <span class="grow" /><span>{{ q.accepted }} / {{ q.groups }} 组通过</span
      ><progress
        aria-label="队列已通过组数"
        :value="q.accepted"
        :max="q.groups"
      />
      <button
        v-if="mine"
        class="outline"
        :disabled="busy || !!q.stop_requested || !!lost"
        @click="pause"
      >
        <Pause />{{ q.stop_requested ? "正在暂停" : "暂停交接" }}
      </button>
    </div>
    <FieldSettings
      ref="settings"
      v-model:simple="simple"
      v-model:map="map"
      v-model:advance="advance"
      v-model:only-new="onlyNew"
      :run="run"
      :owned="mine && placed?.id === visitId"
      :lost="!!lost"
      :scope="visitId"
    />
    <small v-if="mine"
      >暂停交接会等待当前组结束。中止本组请展开录制进度里的“取消本次”。</small
    >
    <p v-if="lost" role="alert" class="fault">
      状态更新中断 · {{ lost }}。正在重新读取 Hub，未重新发起录制。
    </p>
    <p v-else-if="reviewError" role="alert" class="fault">
      待复核详情读取失败 · {{ reviewError }}。正在自动重试，请稍候。
    </p>
    <p v-if="q.fault === 'QUEUE_CHANGED'" role="alert" class="fault">
      到位确认或队列执行权已失效，本组未完成。已归档的数据保留。
      <template v-if="q.pending">请先复核待审的 {{ q.pending }} 组。</template>
      重新核验本站设备并确认位置后，只补采未完成的组。
    </p>
    <p v-else-if="q.fault" role="alert" class="fault">{{ q.fault }}</p>
    <p v-if="q.held && !mine" class="notice">
      已有终端持有执行权。失联后等待当前录制结束，重新核对本站即可恢复。
    </p>
    <section class="paper stack">
      <div class="flow">
        <h2 class="row">
          <MapPin />第 {{ visit.ordinal }} / {{ q.visits.length }} 次到访
        </h2>
        <small
          >{{ visit.lines.length }} 组配置 · 已通过
          {{ visit.lines.filter((l) => l.state === "accepted").length }}
          组</small
        >
        <span class="grow" />
        <button
          v-if="!q.held && q.next_visit_id && q.next_visit_id !== visitId"
          class="primary"
          @click="forward"
          :disabled="busy || !!lost"
        >
          前往待采站<ChevronRight />
        </button>
      </div>
      <div v-if="finished && !q.held" class="notice">
        <strong>{{
          q.state === "completed" ? "队列已完成" : "本站配置全部通过"
        }}</strong>
        <span v-if="next"
          >待采 · 第 {{ next.ordinal }} 站　{{ label(next) }}</span
        >
        <span v-else
          >实际到访
          {{ q.visits.filter((v) => v.lines.some((l) => l.attempts)).length }}
          站 · 通过 {{ q.accepted }} 组 · 待审 {{ q.pending }} 组 · 队列剩余
          {{ q.groups - q.accepted }} 组</span
        >
        <a v-if="!next" :href="'#coverage/' + q.job_id"
          >查看 Job 覆盖与补采清单</a
        >
      </div>
      <div v-if="q.held && active" role="status" class="notice">
        <strong
          >第 {{ activeIndex + 1 }} / {{ visit.lines.length }} 组　{{
            radio(q.plans[active.task_id])
          }}
          · {{ legLabel(active.leg) }} · {{ groupStatus(active) }}</strong
        >
        <span
          >目标 {{ q.plans[active.task_id].capture.target_count }}
          {{ unit(active) }} · 请保持设备供电和位置不变</span
        >
        <span v-for="(device, role) in paths" :key="role"
          >{{ airRole(active.leg, role) }} · {{ device.port }} ·
          {{
            device.path === "cache"
              ? "无线缓存"
              : device.path === "air"
                ? "无线控制"
                : "有线"
          }}</span
        >
      </div>
      <CaptureProgress
        v-if="
          q.held &&
          active &&
          run &&
          run.run_id === active.run_id &&
          [
            'settling',
            'arming',
            'recording',
            'draining',
            'finalizing',
          ].includes(run.state)
        "
        :key="run.run_id"
        :run="run"
        :cached="cached"
        :read-only="!mine || !!lost"
        @cancel="cancel"
      />
      <VisitMap
        v-if="map"
        v-show="!q.held && !pending.length"
        :queue="q"
        :visit="visit"
        :previous="previous"
        :actual="actual"
        :compact="simple"
        :only-new="onlyNew"
        :locked="!editable"
        @preview="preview = $event"
      />
      <MoveGuide
        v-if="!q.held && !pending.length && !finished && !preview"
        :points="visit.setup.points"
        :previous="previous"
      />
      <details
        :key="visitId + String(simple)"
        :open="!simple"
        class="placements"
      >
        <summary>设备与实测位置</summary>
        <div class="points">
          <div v-for="p in visit.setup.points" :key="p.role" class="point">
            <strong>{{ sceneRole(p.role) }} · {{ p.code }}</strong
            ><small>{{ p.label }} · {{ p.reference }}</small>
            <span>{{ p.xyz_m.join(" / ") }} m</span>
            <small>{{ p.orientation || "朝向待现场核对" }}</small>
            <template v-if="!q.held && q.next_visit_id === visitId">
              <label class="row"
                ><input
                  type="checkbox"
                  v-model="override[p.role]"
                  :disabled="busy"
                  @change="confirm = false"
                />填写实测位置</label
              >
              <div class="measuredXYZ" v-if="override[p.role]">
                <input
                  v-for="(k, i) in ['X', 'Y', 'Z']"
                  :aria-label="p.role + ' ' + k"
                  :key="k"
                  type="number"
                  step="any"
                  v-model.number="positions[p.role][i]"
                  :disabled="busy"
                  @input="confirm = false"
                />
              </div>
            </template>
          </div>
        </div>
      </details>
      <div
        v-if="!q.held && q.next_visit_id === visitId && !q.pending"
        class="stack verification"
      >
        <div class="flow manualCheck">
          <button class="outline" :disabled="busy || !!lost" @click="inspect()">
            <RefreshCw />核验本站设备</button
          ><small>{{ pathSummary || "确认就绪时自动核验设备与接法" }}</small>
        </div>
        <template v-if="scan">
          <div v-if="!scan.can_start" class="fault" role="alert">
            <strong>暂时无法开始</strong>
            <div
              v-for="l in scan.lines.filter((x) => !x.can_start)"
              :key="l.line_id"
            >
              {{
                l.items
                  .filter((i) =>
                    ["warning", "unknown", "fail"].includes(i.state),
                  )
                  .map((i) => i.name + " · " + i.reason)
                  .join(" · ")
              }}
            </div>
          </div>
          <template v-else>
            <div class="notice" v-if="changes.length">
              <p v-for="(d, i) in changes" :key="i">
                {{ d.role }} · {{ d.field }}　{{ d.expected }} → {{ d.actual }}
              </p>
              <label class="row"
                ><input
                  type="checkbox"
                  v-model="accept"
                  @change="confirm = false"
                />按当前接法继续</label
              >
            </div>
            <input
              class="visitMemo"
              placeholder="本站摆位备注（可选）"
              v-model.trim="reason"
            />
          </template>
        </template>
        <div class="startAction">
          <FieldReady
            :model-value="confirm"
            @update:model-value="setReady"
            :disabled="
              busy ||
              !!lost ||
              preview ||
              (!!changes.length && !!scan?.can_start && !accept)
            "
          />
          <button
            class="primary"
            :disabled="
              busy ||
              preview ||
              !scan?.can_start ||
              !confirm ||
              (!!changes.length && !accept) ||
              !!lost
            "
            @click="begin"
          >
            <Play />确认并开始本站
          </button>
        </div>
      </div>
      <CalibrationCard
        v-if="!simple"
        :tasks="[...new Set(visit.lines.map((l) => l.task_id))]"
      />
      <div class="configuration">
        <article
          v-for="(l, index) in visit.lines"
          :key="l.line_id"
          class="slot"
          :class="l.state"
          :draggable="!!canMove(blockIndex(l))"
          @dragstart="dragging = { id: visitId, index: blockIndex(l) }"
          @dragover.prevent
          @drop.prevent="drop(visitId, blockIndex(l))"
        >
          <div class="flow">
            <div
              v-if="
                canMove(blockIndex(l)) &&
                blocks[blockIndex(l)][0] === l &&
                blocks.length > 1
              "
              class="row controls"
            >
              <GripVertical />
              <button
                class="icon"
                aria-label="配置上移"
                title="整站配置上移"
                :disabled="!canMove(blockIndex(l) - 1)"
                @click="move(visitId, blockIndex(l), blockIndex(l) - 1)"
              >
                <ArrowUp />
              </button>
              <button
                class="icon"
                aria-label="配置下移"
                title="整站配置下移"
                :disabled="!canMove(blockIndex(l) + 1)"
                @click="move(visitId, blockIndex(l), blockIndex(l) + 1)"
              >
                <ArrowDown />
              </button>
            </div>
            <strong
              >{{ index + 1 }}　{{ radio(q.plans[l.task_id]) }} ·
              {{ legLabel(l.leg) }}</strong
            >
            <small
              >原站 {{ l.station_no }} ·
              {{ q.plans[l.task_id].radio.period_us / 1000 }} ms · 目标
              {{ q.plans[l.task_id].capture.target_count }} {{ unit(l) }} · 静置
              {{ q.plans[l.task_id].capture.settle_ms / 1000 }} s</small
            >
            <span class="grow" /><strong class="state">{{
              groupStatus(l)
            }}</strong>
            <span v-if="l.matched != null">{{ l.matched }} {{ unit(l) }}</span>
            <button
              v-if="l.package_id && l.state !== 'recording'"
              class="link"
              :disabled="readingReview && l.state === 'review'"
              @click="open(l)"
            >
              <Activity />{{ show === l.package_id ? "收起" : "查看 Package" }}
            </button>
          </div>
          <small v-if="l.failure" class="issue">{{
            l.failure === "QUEUE_CHANGED"
              ? "执行中断，请重新核验并补采本组"
              : l.failure
          }}</small>
          <div
            v-if="l.package_id && l.state === 'review' && records[l.package_id]"
            class="flow details"
          >
            <WindowContinuity
              v-if="q.review === 'visit'"
              :summary="records[l.package_id].continuity"
            />
            <label v-if="q.review === 'visit' && canReview" class="row"
              ><input
                type="checkbox"
                v-model="selected"
                :disabled="!eligible(l)"
                :value="l.package_id"
              />勾选通过</label
            >
            <small
              v-for="r in records[l.package_id].reports"
              :key="r.item_id"
              >{{ metric(r) || "请打开查看详情" }}</small
            >
          </div>
        </article>
      </div>
      <div
        v-if="q.review === 'visit' && pending.length && canReview"
        class="flow batchReview"
      >
        <small>逐组核对数据后勾选。拒收请进入对应 Package 填写原因。</small
        ><span class="grow" />
        <button
          class="primary"
          :disabled="!selected.length || busy"
          @click="submit(selected)"
        >
          <ClipboardCheck />通过已选 {{ selected.length }} 组
        </button>
      </div>
    </section>
    <section v-if="current" :key="show" class="paper stack">
      <div class="flow">
        <h2>Package · {{ show.slice(-8) }}</h2>
        <small>{{ current.g.matched }} 个共同事件</small
        ><span class="grow" /><button class="outline" @click="show = ''">
          关闭详情
        </button>
      </div>
      <CaptureReview
        v-if="current.g.status === 'pending_review'"
        :group="current.g"
        :reports="current.reports"
        :gaps="current.gaps"
        :continuity="current.continuity"
        :disabled="!canReview"
        @detail="report = !report"
        @decide="(d) => submit([show], d)"
      />
      <Quality
        v-if="report || current.g.status !== 'pending_review'"
        :reports="current.reports"
        :gaps="current.gaps"
        :continuity="current.continuity"
      />
      <Waves
        v-if="current.g.matched"
        :path="'packages/' + show"
        :total="Math.min(current.g.matched, current.g.target_count)"
        :unit="current.g.items.length === 2 ? '对' : '包'"
        :incomplete="current.g.status === 'incomplete'"
      />
    </section>
    <details class="paper">
      <summary>全部到访与排序　{{ q.visits.length }} 站</summary>
      <div
        class="flow lined"
        v-for="v in route"
        :key="v.visit_id"
        :draggable="!frozen(v)"
        @dragstart="dragging = { id: '', index: v.ordinal - 1 }"
        @dragover.prevent
        @drop.prevent="drop('', v.ordinal - 1)"
      >
        <div class="row controls" v-if="!frozen(v)">
          <GripVertical />
          <button
            class="icon"
            aria-label="到访上移"
            :disabled="v.ordinal === 1 || frozen(q.visits[v.ordinal - 2])"
            @click="move('', v.ordinal - 1, v.ordinal - 2)"
          >
            <ArrowUp />
          </button>
          <button
            class="icon"
            aria-label="到访下移"
            :disabled="
              v.ordinal === q.visits.length || frozen(q.visits[v.ordinal])
            "
            @click="move('', v.ordinal - 1, v.ordinal)"
          >
            <ArrowDown />
          </button>
        </div>
        <button
          class="link"
          :disabled="q.held || busy || !!lost"
          @click="
            lostConnection();
            choose(v.visit_id);
          "
        >
          #{{ v.ordinal }}　{{ label(v) }}
        </button>
        <span class="grow" /><small
          >通过 {{ v.lines.filter((l) => l.state === "accepted").length }} /
          {{ v.lines.length }}</small
        >
      </div>
      <small v-if="!visibleVisits.length">当前筛选已无待采站。</small>
      <div class="flow lined">
        <button class="outline" :disabled="page === 0" @click="page--">
          上一页</button
        >{{ page + 1 }} / {{ Math.max(1, Math.ceil(visibleVisits.length / 12))
        }}<button
          class="outline"
          :disabled="(page + 1) * 12 >= visibleVisits.length"
          @click="page++"
        >
          下一页</button
        ><span class="grow" /><button
          class="link"
          :disabled="!editable || !!q.pending"
          @click="discard"
        >
          <Trash2 />移除队列
        </button>
      </div>
    </details>
  </div>
  <p v-else>{{ lost || "读取队列…" }}</p>
</template>
<style scoped>
.console {
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
  overflow-wrap: anywhere;
}
.placements summary {
  padding-block: 10px;
  color: var(--secondary);
}
.simple {
  max-width: 970px;
  margin-inline: auto;
}
.simple .slot {
  padding-block: 9px;
}
.startAction {
  display: grid;
  gap: 8px;
  grid-template-columns: repeat(auto-fit, minmax(min(235px, 100%), 1fr));
}
.measuredXYZ {
  display: grid;
  gap: 5px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.simple .verification .manualCheck,
.simple .visitMemo {
  order: 1;
}
.simple .placements {
  order: 1;
}
.simple .configuration,
.simple .batchReview {
  order: 2;
}
.simple .startAction {
  background: var(--panel);
  padding-block: 8px;
  border-block: 1px solid var(--line);
}
.simple .paper {
  min-width: 0;
}
.simple .primary {
  min-height: 48px;
}
.simple .notice strong {
  color: var(--action);
  font-size: 17px;
}
.console :deep(.panelBox) {
  display: grid;
  grid-template-columns: minmax(0, 1fr);
  gap: 10px;
  min-width: 0;
}
.console :deep(.line) {
  display: flex;
  flex-wrap: wrap;
  align-items: center;
  gap: 8px;
}
.points {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(210px, 100%), 1fr));
  gap: 12px;
}
.point,
.notice,
.fault {
  background: var(--soft);
  border-radius: 9px;
  padding: 14px;
  display: grid;
  gap: 6px;
  font-size: 14px;
}
.point strong {
  color: var(--action);
}
.point span {
  font-variant-numeric: tabular-nums;
}
.fault {
  color: var(--bad);
  border-left: 4px solid var(--bad);
  background: var(--bad-bg);
}
.configuration {
  border: 1px solid var(--line);
  border-radius: 10px;
}
.slot {
  padding: 15px;
  font-size: 14px;
}
.slot + .slot {
  border-top: 1px solid var(--line);
}
.review .state {
  color: var(--warm);
}
.accepted .state {
  color: var(--success);
}
.rejected .state,
.failed .state {
  color: var(--bad);
}
.connecting,
.recording {
  background: var(--soft);
  color: var(--action);
}
.details {
  margin-top: 10px;
}
.controls {
  gap: 5px;
  cursor: grab;
  color: var(--muted);
}
.controls button {
  height: 30px;
  width: 30px;
  padding: 0;
}
progress {
  accent-color: var(--action);
}
summary {
  cursor: pointer;
  font-size: 15px;
  font-weight: 600;
}
.lined {
  margin: 12px 0;
}
@media (max-width: 640px) {
  .console :deep(button),
  .console :deep(summary),
  .console :deep(label),
  .controls button {
    min-height: 44px;
    min-width: 44px;
  }
  .simple .startAction {
    grid-template-columns: 1fr 1fr;
    gap: 6px;
    padding-block: 0;
    border: none;
  }
  .simple .startAction .primary {
    padding-inline: 4px;
    gap: 4px;
    font-size: 13px;
  }
  .simple .primary {
    width: 100%;
  }
  .console .paper {
    padding: 10px;
  }
  .console .stack {
    gap: 8px;
    min-width: 0;
    grid-template-columns: minmax(0, 1fr);
  }
  .console .row {
    white-space: normal;
  }
  .slot {
    padding: 12px;
  }
  .console .flow {
    gap: 8px;
  }
  .slot .flow small {
    flex-basis: 100%;
  }
  .controls {
    order: 3;
  }
}
</style>
