import { computed, ref, watch } from "vue";
import type { MapStation, Progress } from "./mapModel";

// The plan's ordinal is the physical station number, even in a filtered queue.
export function outstanding(stations: MapStation[], progress: Progress) {
  return stations.filter((s) => {
    const state = progress[s.ordinal] || "unvisited";
    return s.required && (state === "unvisited" || state === "retry");
  });
}
export function useQueueOptions(id: () => string | undefined) {
  const key = computed(() => "csi.queue." + id());
  const onlyNew = ref(false),
    advance = ref(false);
  watch(
    key,
    (k) => {
      let prefs;
      try {
        prefs = JSON.parse(localStorage.getItem(k) || "{}");
      } catch {}
      onlyNew.value = prefs?.onlyNew === true;
      advance.value = prefs?.advance !== false;
    },
    { immediate: true },
  );
  watch([onlyNew, advance], () => {
    if (!id()) return;
    try {
      localStorage.setItem(
        key.value,
        JSON.stringify({ onlyNew: onlyNew.value, advance: advance.value }),
      );
    } catch {}
  });
  return { onlyNew, advance };
}
