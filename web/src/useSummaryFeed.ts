import { ref, onMounted, onUnmounted } from "vue";
import { api } from "./api";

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
    source = new EventSource(
      "/api/v1/events?hub_epoch=" +
        encodeURIComponent(s.hub_epoch) +
        "&after=" +
        s.event_id,
    );
    const reload = () => schedule(400);
    for (const name of [
      "snapshot.required",
      "access.expired",
      "package.reviewed",
      "package.collecting",
      "package.pending_review",
      "package.incomplete",
      "station.skipped",
      "station.resumed",
      "plan.published",
      "queue.changed",
      "queue.created",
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
      "dataset.published",
    ]) {
      source.addEventListener(name, reload);
    }
    source.onerror = () => {
      source?.close();
      schedule(1500);
    };
  }
  async function refresh() {
    const n = ++seq;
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
