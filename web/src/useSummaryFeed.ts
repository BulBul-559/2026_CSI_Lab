import { ref, onMounted, onUnmounted, watch } from "vue";
import { api, who } from "./api";

export type PendingReview = {
  package_id: string;
  station_id: string;
  queue_id: string | null;
  task_name: string;
  job_name: string;
  project_name: string;
  job_id: string;
  ordinal: number;
  archived: number;
  required: number;
};

type Snapshot = { event_id: number; hub_epoch: string };
export function useSummaryFeed<T extends Snapshot>(
  path: () => string,
  interval = 30000,
) {
  const data = ref<T>(),
    failure = ref(""),
    updating = ref(false);
  let seq = 0,
    source: EventSource | undefined,
    timer = 0,
    stopped = false;
  function schedule(delay: number) {
    window.clearTimeout(timer);
    if (!stopped) timer = window.setTimeout(refresh, delay);
  }
  function subscribe(s: Snapshot) {
    source?.close();
    if (!("EventSource" in window)) return;
    const stream = new EventSource(
      "/api/v1/events?hub_epoch=" +
        encodeURIComponent(s.hub_epoch) +
        "&after=" +
        s.event_id,
    );
    source = stream;
    // One snapshot per burst. Keep the deadline from the first event so a
    // steady flow of queue updates cannot postpone the refresh indefinitely.
    let scheduled = false;
    const reload = () => {
      if (!scheduled && stream === source && !updating.value) {
        scheduled = true;
        schedule(400);
      }
    };
    for (const name of [
      "snapshot.required",
      "access.expired",
      "hint.hidden",
      "project.changed",
      "job.created",
      "job.configured",
      "job.changed",
      "task.changed",
      "package.reviewed",
      "package.collecting",
      "package.pending_review",
      "package.incomplete",
      "station.skipped",
      "station.resumed",
      "plan.published",
      "queue.changed",
      "queue.created",
      "queue.reordered",
      "queue.started",
      "queue.reviewed",
      "queue.pausing",
      "queue.discarded",
      "run.created",
      "run.completed",
      "run.interrupted",
      "run.cancelled",
      "run.failed",
      "data.recycled",
      "catalog.recycle",
      "recycle.restored",
      "recycle.purged",
      "release.ready",
    ]) {
      stream.addEventListener(name, reload);
    }
    stream.onerror = () => {
      stream.close();
      if (stream === source && !updating.value && !scheduled) schedule(1500);
    };
  }
  async function refresh() {
    const n = ++seq;
    window.clearTimeout(timer);
    updating.value = true;
    try {
      const result = await api<T>(path());
      if (stopped || n !== seq) return;
      data.value = result;
      failure.value = "";
      schedule(interval);
      subscribe(result);
      return result;
    } catch (e) {
      if (!stopped && n === seq) {
        source?.close();
        failure.value = (e as Error).message;
        schedule(5000);
      }
    } finally {
      if (n === seq) updating.value = false;
    }
  }
  function focus() {
    if (!document.hidden) void refresh();
  }
  watch(
    () => who.value?.operator_id,
    () => {
      data.value = undefined;
      void refresh();
    },
  );
  onMounted(() => {
    void refresh();
    document.addEventListener("visibilitychange", focus);
  });
  onUnmounted(() => {
    stopped = true;
    source?.close();
    window.clearTimeout(timer);
    document.removeEventListener("visibilitychange", focus);
  });
  return { data, failure, refresh, updating };
}
