<script setup lang="ts">
import CalibrationCard from "./CalibrationCard.vue";
import { computed, ref, onMounted, onUnmounted, shallowRef, watch } from "vue";
import {
  ArrowLeft,
  ArrowDown,
  ArrowUp,
  GripVertical,
  MapPin,
  Pause,
  ClipboardCheck,
  Activity,
  ChevronRight,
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
  type Line,
} from "./joint";
import {
  useFieldHandoff,
  type Group,
  type Decision,
  type Run,
} from "./useFieldConsole";
import {
  checkLabel,
  groupLevel,
  metric,
  observation,
  stableGroup,
} from "./stability";
import WindowContinuity from "./WindowContinuity.vue";
import CaptureProgress from "./CaptureProgress.vue";
import FieldSettings from "./FieldSettings.vue";
import MoveGuide from "./MoveGuide.vue";
import VisitVerification, { type Check } from "./VisitVerification.vue";
import VisitRoute from "./VisitRoute.vue";
import VisitPackage, { type RecordView } from "./VisitPackage.vue";
import VisitMap from "./VisitMap.vue";
import { mapGuide, fieldMode } from "./useFieldPrompts";
import { origin, type Origin } from "./movement";
import { useQueueOptions } from "./stationQueue";
const props = defineProps<{ queueId: string; direct?: boolean }>(),
  emit = defineEmits<{ exit: [] }>();
const root = "queues/" + props.queueId;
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
  show = ref("");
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
const retakePlan = computed(() => {
  const lines = visit.value?.lines || [];
  const retakes = lines.flatMap((l, i) =>
    l.state === "rejected" || l.state === "failed" ? [i + 1] : [],
  );
  if (!retakes.length) return "";
  const waiting = lines.filter((l) => l.state === "waiting").length;
  const groups = "补采第 " + retakes.join("、") + " 组";
  const scope = waiting ? groups + "，另有 " + waiting + " 组未采" : groups;
  return (
    scope +
    (q.value?.review === "visit"
      ? "。确认后按本站顺序连续采集，采完集中复核。"
      : "。每组审核通过后才采下一组。")
  );
});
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
  token = "",
  epoch = 0,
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
// A review can release the lease before its HTTP reply reaches this page.
// Retire the previous poll and its timer before any change of execution rights.
function retirePoll() {
  clearTimeout(timer);
  sequence++;
  const id = ++epoch;
  return () => alive && id === epoch;
}
function schedulePoll() {
  timer = window.setTimeout(tick, mine.value || q.value?.held ? 800 : 2500);
}
function execution(fn: (current: () => boolean) => Promise<void>) {
  action(async () => {
    const current = retirePoll();
    try {
      await fn(current);
    } catch (e) {
      if (current()) throw e;
    } finally {
      if (current()) schedulePoll();
    }
  });
}
async function tick() {
  const id = epoch;
  const current = () => alive && id === epoch;
  try {
    if (
      mine.value &&
      !q.value?.stop_requested &&
      run.value?.intent !== "cancelled" &&
      Date.now() - last > 4500
    ) {
      await api(root + "/lease", { token });
      if (!current()) return;
      last = Date.now();
    }
    const state = await api(root + "/status");
    if (!current()) return;
    activeLine.value = state.active_line || "";
    paths.value = state.paths || {};
    run.value = state.run;
    if (!busy.value) {
      if (q.value?.version !== state.version) await refresh();
      else if (reviewError.value && !readingReview.value) void loadPending();
    }
    if (current()) lost.value = "";
  } catch (e) {
    if (!current()) return;
    lostConnection();
    if (!lost.value && mine.value)
      settings.value?.signal("fault", run.value?.run_id || visitId.value);
    lost.value = (e as Error).message;
    if (mine.value && Date.now() - last > 17000) mine.value = false;
  } finally {
    if (current()) schedulePoll();
  }
}
useFieldHandoff(lostConnection, () => {
  // A new operator cannot renew, pause or review under the previous token.
  retirePoll();
  mine.value = false;
  reset();
  schedulePoll();
});
onMounted(async () => {
  const id = epoch;
  try {
    await refresh(true);
  } catch (e) {
    if (alive && id === epoch) error.value = (e as Error).message;
  }
  if (alive && id === epoch) void tick();
});
onUnmounted(() => {
  alive = false;
  retirePoll();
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
  execution(async (valid) => {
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
      token: requestId(),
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
    if (!valid()) return;
    token = data.token;
    mine.value = true;
    placed.value =
      document.hidden || current !== inspection ? undefined : snapshot;
    previous.value = undefined;
    last = Date.now();
    await refresh();
  });
}
function pause() {
  execution(async (valid) => {
    lostConnection();
    await api(root + "/pause", { token });
    if (valid()) await refresh();
  });
}
function cancel(reason: string) {
  execution(async (valid) => {
    const r = run.value;
    if (!r || !mine.value || lost.value || active.value?.run_id !== r.run_id)
      return;
    lostConnection();
    const cancelled = await api<Run>(
      "runs/" + r.run_id + "/cancel",
      { package_id: r.package_id, reason, token },
      "POST",
      r.version,
    );
    if (!valid()) return;
    run.value = cancelled;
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
  });
}
function submit(ids: string[], decision?: Decision) {
  execution(async (valid) => {
    if (!ids.length || !canReview.value) return;
    if (
      !decision &&
      !ids.every((id) =>
        pending.value.some((l) => l.package_id === id && eligible(l)),
      )
    )
      return;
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
    const result = await api<Pick<Queue, "lease_until">>(
      root + "/reviews",
      {
        visit_id: visitId.value,
        selected: items,
        token: mine.value ? token : undefined,
      },
      "POST",
      q.value!.version,
    );
    if (!valid()) return;
    if (result.lease_until === null) mine.value = false;
    const currentVisit = visitId.value;
    await refresh();
    if (
      !valid() ||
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
function eligible(l: Line) {
  const rec = records.value[l.package_id!];
  return (
    rec &&
    rec.g.status === "pending_review" &&
    rec.g.version === l.package_version &&
    rec.reports.length > 0 &&
    rec.reports.length === rec.g.items.length &&
    rec.g.items.every((i) =>
      rec.reports.some((r) => r.item_id === i.item_id && r.role === i.role),
    ) &&
    rec.reports.every((r) => !!metric(r))
  );
}
const recommended = computed(() =>
  pending.value
    .filter((line) => {
      if (!eligible(line)) return false;
      const { g, reports, continuity } = records.value[line.package_id!];
      return (
        continuity?.missing === 0 &&
        continuity.selected === g.target_count &&
        stableGroup(reports, g.target_count)
      );
    })
    .map((line) => line.package_id!),
);
// Opening a freshly evaluated package invalidates its previous checkmark.
watch(records, (now, prior) => {
  selected.value = selected.value.filter((id) =>
    now[id]?.reports.every((r) =>
      prior[id]?.reports.some((old) => old.quality_id === r.quality_id),
    ),
  );
});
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
      <p
        v-if="
          retakePlan && !q.held && q.next_visit_id === visitId && !q.pending
        "
        class="notice"
        role="status"
      >
        {{ retakePlan }} 已通过的组不会重录。
      </p>
      <VisitVerification
        v-if="!q.held && q.next_visit_id === visitId && !q.pending"
        :simple="simple"
        :busy="busy"
        :lost="!!lost"
        :path-summary="pathSummary"
        :scan="scan"
        :changes="changes"
        :confirm="confirm"
        :preview="preview"
        v-model:accept="accept"
        v-model:reason="reason"
        @inspect="inspect()"
        @ready="setReady"
        @begin="begin"
      />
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
          @dragend="dragging = undefined"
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
            <strong
              class="health"
              :class="groupLevel(records[l.package_id].reports)"
              >{{ checkLabel(records[l.package_id].reports) }}</strong
            >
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
              >{{ observation(r) }}</small
            >
          </div>
        </article>
      </div>
      <div
        v-if="q.review === 'visit' && pending.length && canReview"
        class="flow batchReview"
      >
        <small
          >合格组可一起勾选。提醒组请逐项核对，警戒组请打开 Package
          确认。</small
        ><span class="grow" />
        <button
          class="outline"
          :disabled="!recommended.length || busy"
          @click="selected = [...new Set([...selected, ...recommended])]"
        >
          勾选合格组（{{ recommended.length }}）
        </button>
        <button
          class="primary"
          :disabled="!selected.length || busy"
          @click="submit(selected)"
        >
          <ClipboardCheck />通过已选 {{ selected.length }} 组
        </button>
      </div>
    </section>
    <VisitPackage
      v-if="current"
      :key="show"
      :current="current"
      :can-review="canReview"
      @close="show = ''"
      @decide="(d) => submit([show], d)"
    />
    <VisitRoute
      :visits="q.visits"
      :only-new="onlyNew"
      :simple="simple"
      :editable="!!editable"
      :pending="!!q.pending"
      @select="
        (id) => {
          lostConnection();
          choose(id);
        }
      "
      @move="(from, to) => move('', from, to)"
      @discard="discard"
    />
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
.measuredXYZ {
  display: grid;
  gap: 5px;
  grid-template-columns: repeat(3, minmax(0, 1fr));
}
.simple .placements {
  order: 1;
}
.simple .configuration,
.simple .batchReview {
  order: 2;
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
.verification :deep(.notice),
.verification :deep(.fault),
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
.verification :deep(.fault),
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
  overflow-wrap: anywhere;
}
.health {
  flex-basis: 100%;
}
.health.stable {
  color: var(--success);
}
.health.review,
.health.insufficient {
  color: var(--warm);
}
.health.retake {
  color: var(--bad);
}
:deep(.controls) {
  gap: 5px;
  cursor: grab;
  color: var(--muted);
}
:deep(.controls button) {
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
@media (max-width: 640px) {
  .console :deep(button),
  .console :deep(summary),
  .console :deep(label),
  :deep(.controls button) {
    min-height: 44px;
    min-width: 44px;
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
  :deep(.controls) {
    order: 3;
  }
}
</style>
