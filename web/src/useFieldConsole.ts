import {
  computed,
  onBeforeUnmount,
  onMounted,
  ref,
  watch,
  type Ref,
} from "vue";
import { api, action, busy, error, who, type Site, type XYZ } from "./api";
import { origin, type Origin, type Target } from "./movement";
import type { Task, Stop, Device, Mode, Capabilities } from "./planning";
import type { Report } from "./Quality.vue";
import type { Continuity } from "./WindowContinuity.vue";
import type { Note } from "./ReviewTools.vue";
import { sealedCounts, type ItemCounts } from "./captureCounts";

type Visit = Stop & {
  tx: Site & { orientation?: unknown };
  task: Task & { job_id: string };
  plan_version_id: string;
  job_name: string;
};
type Item = ItemCounts & {
  item_id: string;
  missing_reason?: string;
};
export type Group = {
  leg?: string;
  run_id: string;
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
export type Run = {
  run_id: string;
  count_unit: "packet" | "pair";
  state: string;
  station_id: string;
  remaining_ms: number;
  settle_ms: number;
  matched: number;
  target_count: number;
  version: number;
  intent: string;
  package_id: string | null;
  items: (Pick<Item, "role" | "record_count"> & { end_received?: number })[];
  transfer?: {
    protocol: "RANGE";
    current_window?: number;
    shrinks?: number;
    total: number;
    verified: number;
    fps: number | null;
    eta_seconds: number | null;
    lanes: Record<
      string,
      { verified: number; total: number; retries: number; fps?: number }
    >;
  } | null;
};
type Session = {
  session_id: string;
  client_id: string;
  task_id?: string;
  state: string;
  version: number;
  generation: number;
  fault?: string;
  config: Mode;
  devices: Record<string, { port: string; path: string }>;
};
type NodeInfo = {
  name: string;
  online: boolean;
  revoked_at?: number;
  devices: { port: string }[];
};
type View = {
  session:
    | (Pick<Session, "session_id" | "state" | "version" | "generation"> & {
        queue_id: string | null;
        device_check_id: string | null;
      })
    | null;
  active_run: Run | null;
  pending_review: (Pick<Group, "package_id"> & { queue_id: string | null })[];
  nodes: NodeInfo[];
};
export const labels: Record<string, string> = {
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

export type Review = {
  review_id: string;
  decision: string;
  reason: string;
  evidence: Record<string, string>;
};
export type Decision = {
  decision: "accepted" | "rejected";
  evidence: Record<string, string>;
  reason: string;
};

// An offline/online cycle can finish between two successful Hub polls.
// Keep drafts on brief interruptions, but never hand them to another operator.
export function useFieldHandoff(invalidate: () => void, handoff: () => void) {
  function background() {
    if (document.hidden) invalidate();
  }
  onMounted(() => {
    document.addEventListener("visibilitychange", background);
    window.addEventListener("offline", invalidate);
    window.addEventListener("pagehide", invalidate);
  });
  onBeforeUnmount(() => {
    document.removeEventListener("visibilitychange", background);
    window.removeEventListener("offline", invalidate);
    window.removeEventListener("pagehide", invalidate);
  });
  watch(
    [() => who.value?.client_id, () => who.value?.operator_id],
    () => {
      invalidate();
      handoff();
    },
    { flush: "sync" },
  );
}

export function useFieldConsole(stationId: Ref<string | undefined>) {
  const devices = ref<Device[]>([]),
    cacheLimit = ref<number>(),
    modes = ref<Mode[]>([]),
    station = ref<Visit>();
  const view = ref<View>(),
    session = ref<Session>(),
    pending = ref<Group>(),
    managed = computed(
      () =>
        !!(
          view.value?.session?.queue_id || view.value?.session?.device_check_id
        ),
    ),
    otherTerminal = computed(
      () =>
        !managed.value &&
        !!session.value?.task_id &&
        session.value.client_id !== who.value?.client_id,
    ),
    reviewQueue = computed(() => view.value?.pending_review[0]?.queue_id),
    online = ref(false),
    run = computed(() => view.value?.active_run),
    here = computed(() =>
      run.value?.station_id === stationId.value ? run.value : undefined,
    ),
    ready = computed(
      () =>
        online.value &&
        station.value?.station_id === stationId.value &&
        !changing.value,
    );
  const history = ref<Group[]>([]),
    group = ref<Group>(),
    note = ref(""),
    arrival = ref(false);
  const recorded = ref<Origin>();
  const terminal = ref<Run>();
  // A short recording may already be sealed when /snapshot is read again.
  // Only the run started in this page can supply a terminal notification.
  const promptRun = computed(() => {
    const candidate = here.value ?? terminal.value;
    return candidate &&
      candidate.station_id === stationId.value &&
      candidate.run_id === recorded.value?.id &&
      !managed.value &&
      !otherTerminal.value
      ? candidate
      : undefined;
  });
  const targets = computed<Target[]>(() => {
    const s = station.value;
    if (!s) return [];
    const cfg = s.task.radio;
    return [
      { ...s.tx, role: "tx", device_id: cfg.tx_device_id },
      ...s.rx.map((p) => ({
        ...p,
        orientation: p.orientation || p.default_orientation,
        device_id: cfg.rx.find((r) => r.role === p.role)?.device_id || "",
      })),
    ];
  });
  const notice = ref<{ text: string; fault: boolean }>();
  const stateMessage = computed(() => notice.value?.text || ""),
    isFault = computed(() => !online.value || !!notice.value?.fault),
    actual = ref<Record<string, string>>({}),
    log = ref<Review[]>([]),
    notes = ref<Note[]>([]),
    reports = ref<Report[]>([]),
    continuity = ref<Continuity | null>(),
    gaps = ref(0);
  const activeForTask = computed(
    () =>
      station.value &&
      !managed.value &&
      session.value?.task_id === station.value.task.task_id &&
      session.value.state === "ready",
  );
  const latest = computed(() => history.value[0]?.package_id);
  const counts = computed(() =>
    group.value?.items.length ? sealedCounts(group.value) : undefined,
  );
  const roles = computed(() =>
    Object.entries(session.value?.devices ?? {}).filter(
      ([role]) => role !== "tx",
    ),
  );
  const cached = computed(() =>
    roles.value.filter(([, d]) => d.path === "cache").map(([role]) => role),
  );
  const visible = computed(() => {
    if (group.value)
      return counts.value?.replay ? "packages/" + group.value.package_id : "";
    if (
      managed.value ||
      session.value?.state !== "ready" ||
      (stationId.value && !activeForTask.value)
    )
      return "";
    return roles.value.some(([, d]) => d.path === "usb")
      ? "sessions/" + session.value.session_id
      : "";
  });
  const changing = ref(false),
    mapRevision = ref(0);
  // Station navigation is independent of device/session state. Monotonic IDs
  // prevent a slow history, package or poll response from overwriting a newer station.
  let alive = true,
    timer: number,
    lastLease = 0,
    request = 0,
    selection = 0,
    seen = "";
  async function selectGroup(id?: string) {
    const n = ++selection;
    if (!id) {
      group.value = undefined;
      reports.value = [];
      continuity.value = undefined;
      gaps.value = 0;
      log.value = [];
      notes.value = [];
      return;
    }
    const path = "packages/" + id;
    const [g, r, q, a] = await Promise.all([
      api<Group>(path),
      api(path + "/reviews"),
      api(path + "/quality"),
      api(path + "/annotations"),
    ]);
    if (n !== selection || !alive || g.station_id !== stationId.value) return;
    group.value = g;
    reports.value = q.items;
    gaps.value = q.sequence_gaps;
    continuity.value = q.window_continuity;
    log.value = r.items;
    notes.value = a.items;
  }
  async function refresh(focusId?: string) {
    const seq = ++request;
    const current = () => alive && seq === request;
    const id = stationId.value;
    try {
      const snap = await api<View>("snapshot");
      if (!current()) return;
      const old = session.value,
        s = snap.session,
        r = snap.active_run;
      const was = run.value;
      if (!online.value) notice.value = undefined;
      view.value = snap;
      if (
        old?.session_id !== s?.session_id ||
        old?.generation !== s?.generation ||
        old?.version !== s?.version ||
        s?.state !== "ready" ||
        managed.value ||
        otherTerminal.value
      ) {
        arrival.value = false;
      }
      if (s) {
        if (
          old?.session_id !== s.session_id ||
          old?.version !== s.version ||
          old.generation !== s.generation
        ) {
          const detail = await api<Session>("sessions/" + s.session_id);
          if (!current()) return;
          session.value = detail;
        }
        if (
          !managed.value &&
          !otherTerminal.value &&
          s.state !== "stopping" &&
          Date.now() - lastLease > 4500
        ) {
          await api("sessions/" + s.session_id + "/lease", {
            generation: s.generation,
          });
          if (!current()) return;
          lastLease = Date.now();
        }
      } else if (old) {
        session.value = undefined;
        const closed = await api("sessions/" + old.session_id);
        if (!current()) return;
        notice.value = closed.fault
          ? { text: "会话异常 · " + closed.fault, fault: true }
          : { text: "设备已停发", fault: false };
      }
      const waiting = snap.pending_review[0]?.package_id;
      if (waiting !== pending.value?.package_id) {
        const p = waiting ? await api<Group>("packages/" + waiting) : undefined;
        if (!current()) return;
        pending.value = p;
      }
      online.value = true;
      if (!id) return;
      if (r?.station_id === id && was?.run_id !== r.run_id) {
        arrival.value = false;
        notice.value = undefined;
        await selectGroup();
      }
      if (!changing.value && r?.station_id === id) return;
      const root = "stations/" + id;
      const last = (
        await api<{ items: (Run & { status?: string; failure?: string })[] }>(
          root + "/history?limit=1",
        )
      ).items[0];
      if (!current()) return;
      terminal.value =
        last &&
        ["completed", "failed", "interrupted", "cancelled"].includes(last.state)
          ? last
          : undefined;
      const key = [
        last?.run_id,
        last?.state,
        last?.status,
        last?.package_id,
      ].join("/");
      if (seen === key && !changing.value && !focusId) return;
      const [v, list] = await Promise.all([
        api<Visit>(root),
        api("packages?station_id=" + id),
      ]);
      if (!current()) return;
      if (seen) {
        arrival.value = false;
        note.value = "";
        mapRevision.value++;
      }
      station.value = v;
      history.value = list.items.filter(
        (p: Group) => p.status !== "collecting",
      );
      if (last && !last.package_id && r?.station_id !== id)
        notice.value = {
          text: labels[last.state] + (last.failure ? " · " + last.failure : ""),
          fault: last.state !== "cancelled",
        };
      if (r?.station_id !== id) await selectGroup(focusId ?? latest.value);
      if (!current()) return;
      changing.value = false;
      seen = key;
    } catch (e) {
      if (!current()) return;
      online.value = false;
      notice.value = { text: (e as Error).message, fault: true };
    }
  }
  async function poll() {
    clearTimeout(timer);
    if (!alive) return;
    if (!busy.value) await refresh();
    clearTimeout(timer);
    if (alive)
      timer = window.setTimeout(
        poll,
        run.value || changing.value || session.value?.state === "configuring"
          ? 350
          : 1150,
      );
  }
  watch(stationId, () => {
    request++;
    terminal.value = undefined;
    changing.value = true;
    seen = "";
    actual.value = {};
    note.value = "";
    arrival.value = false;
    notice.value = undefined;
    selectGroup();
    poll();
  });
  onMounted(async () => {
    changing.value = !!stationId.value;
    poll();
    try {
      devices.value = (await api("devices")).items;
      const capabilities = await api<Capabilities>("capabilities");
      modes.value = capabilities.modes;
      cacheLimit.value = capabilities.cache_limit;
    } catch (e) {
      error.value = (e as Error).message;
    }
  });
  onBeforeUnmount(() => {
    alive = false;
    clearTimeout(timer);
  });
  function start(data: object) {
    action(async () => {
      if (managed.value) return;
      arrival.value = false;
      const id = stationId.value;
      request++;
      notice.value = undefined;
      try {
        await api("sessions/preflight", data);
        if (!alive || id !== stationId.value) return;
        session.value = await api("sessions", data);
      } catch (e) {
        if (!id) throw e;
        if (alive && id === stationId.value)
          notice.value = {
            text: "连接失败 · " + (e as Error).message,
            fault: true,
          };
        return;
      }
      await refresh();
    });
  }
  function claim() {
    action(async () => {
      const s = session.value;
      if (
        !otherTerminal.value ||
        run.value ||
        s?.state !== "ready" ||
        !online.value
      )
        return;
      arrival.value = false;
      request++;
      try {
        await api(
          "sessions/" + s.session_id + "/claim",
          { generation: s.generation },
          "POST",
          s.version,
        );
      } finally {
        await refresh();
      }
    });
  }
  function stop() {
    action(async () => {
      if (managed.value || otherTerminal.value || !session.value) return;
      arrival.value = false;
      request++;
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
    return { source: "measured", xyz_m: xyz as XYZ };
  }
  function record() {
    action(async () => {
      if (
        !ready.value ||
        !activeForTask.value ||
        otherTerminal.value ||
        !arrival.value ||
        document.hidden ||
        run.value ||
        pending.value
      )
        return;
      request++;
      const root = "stations/" + stationId.value;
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
      try {
        await api(root + "/preflight", args);
        if (
          !alive ||
          stationId.value !== v.station_id ||
          !arrival.value ||
          document.hidden
        )
          return;
        const result = await api<Run>(root + "/runs", args, "POST", v.version);
        const measured = Object.fromEntries(
          args.arrival.rx.map((r) => [r.role, r.xyz_m]),
        );
        measured.tx = args.arrival.tx.xyz_m;
        recorded.value =
          alive &&
          stationId.value === v.station_id &&
          !document.hidden &&
          arrival.value
            ? origin(
                result.run_id,
                v.plan_version_id,
                v.ordinal,
                targets.value,
                measured,
              )
            : undefined;
      } catch (e) {
        if (alive && stationId.value === v.station_id) {
          arrival.value = false;
          notice.value = {
            text: "录制启动失败 · " + (e as Error).message,
            fault: true,
          };
        }
        return;
      }
      notice.value = undefined;
      await selectGroup();
      arrival.value = false;
      await refresh();
    });
  }

  function cancel(reason: string) {
    action(async () => {
      if (managed.value || otherTerminal.value || !here.value) return;
      request++;
      const r = here.value!;
      await api(
        "runs/" + r.run_id + "/cancel",
        { package_id: r.package_id, reason: reason.trim() },
        "POST",
        r.version,
      );
      await refresh();
    });
  }
  function decide(data: Decision, accepted?: () => Promise<void>) {
    action(async () => {
      if (
        !ready.value ||
        run.value ||
        !group.value ||
        managed.value ||
        reviewQueue.value
      )
        return;
      request++;
      const g = group.value;
      const args = {
        ...data,
        prior_review_id: log.value.at(-1)?.review_id || null,
        quality_ids: Object.fromEntries(
          reports.value.map((q) => [q.item_id, q.quality_id]),
        ),
      };
      await api(
        "packages/" + g.package_id + "/reviews",
        args,
        "POST",
        g.version,
      );
      if (stationId.value === g.station_id && alive) {
        await refresh(g.package_id);
        if (
          alive &&
          stationId.value === g.station_id &&
          g.status === "pending_review" &&
          data.decision === "accepted" &&
          group.value?.status === "accepted" &&
          group.value.package_id === g.package_id &&
          latest.value === g.package_id &&
          !pending.value &&
          !run.value
        )
          await accepted?.();
      }
    });
  }
  return {
    devices,
    recorded,
    targets,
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
  };
}
