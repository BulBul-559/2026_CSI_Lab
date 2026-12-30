import { computed, nextTick, onUnmounted, ref, watch } from "vue";
import { api, error, type Project, type Scene } from "./api";
import { type CatalogMode, type CatalogRow, levels } from "./catalog";
import type { Job } from "./planning";

export function useCatalogListing(props: {
  initial: CatalogMode;
  project?: Project;
  scene?: Scene;
  job?: Job;
}) {
  const pane = ref<HTMLElement>();
  const kind = ref(props.initial);
  const scope = ref<Partial<CatalogRow>>({
    ...(props.project
      ? {
          project_id: props.project.project_id,
          project_name: props.project.name,
          scene_version_id: props.scene?.scene_version_id,
        }
      : {}),
    ...(kind.value === "tasks" && props.job
      ? { job_id: props.job.job_id, job_name: props.job.name }
      : {}),
  });
  const parents = computed(() =>
    [
      {
        level: "projects" as const,
        id: scope.value.project_id,
        name: scope.value.project_name,
      },
      {
        level: "jobs" as const,
        id: scope.value.job_id,
        name: scope.value.job_name,
      },
      {
        level: "tasks" as const,
        id: scope.value.task_id,
        name: scope.value.task_name || scope.value.tx_code,
      },
      {
        level: "packages" as const,
        id: scope.value.package_id,
        name: scope.value.package_id?.slice(-8),
      },
    ].filter((p, i) => p.id && i < index.value),
  );
  const index = computed(() => levels.indexOf(kind.value));
  // Leave the previous page inert until the matching rows and renderer can swap together.
  const loadedKind = ref(kind.value);
  const list = ref<CatalogRow[]>([]);
  const loading = ref(false),
    q = ref(""),
    status = ref(""),
    total = ref(0),
    offset = ref(0);
  const limit = 30;
  const noteMode = computed(() => index.value > 2);
  const located = ref("");
  function layerScope() {
    const f: Record<string, string> = { q: q.value, status: status.value };
    for (const p of parents.value) f[p.level.slice(0, -1) + "_id"] = p.id!;
    if (scope.value.scene_version_id && index.value > 0)
      f.scene_version_id = scope.value.scene_version_id;
    return f;
  }
  let serial = 0;
  async function load() {
    const request = ++serial,
      requestedKind = kind.value;
    loading.value = true;
    const search = new URLSearchParams({
      q: q.value.trim(),
      limit: String(limit),
      offset: String(offset.value),
    });
    for (const p of parents.value)
      search.set(p.level.slice(0, -1) + "_id", p.id!);
    if (scope.value.scene_version_id && index.value > 0)
      search.set("scene_version_id", scope.value.scene_version_id);
    if (noteMode.value && status.value) search.set("status", status.value);
    try {
      const result = await api<{ total: number; items: CatalogRow[] }>(
        "manage/" + kind.value + "?" + search,
      );
      if (request !== serial) return;
      loadedKind.value = requestedKind;
      list.value = result.items;
      total.value = result.total;
      if (!list.value.length && total.value && offset.value) {
        offset.value = 0;
        return;
      }
      if (pane.value) pane.value.scrollTop = 0;
      if (located.value) {
        await nextTick();
        pane.value
          ?.querySelector('[aria-current="true"]')
          ?.scrollIntoView({ block: "nearest" });
      }
    } catch (e) {
      if (request === serial) {
        list.value = [];
        total.value = 0;
        error.value = (e as Error).message;
      }
    } finally {
      if (request === serial) loading.value = false;
    }
  }
  let debounce: number;
  watch([q, status, kind, scope], () => {
    offset.value = 0;
  });
  watch([kind, scope, q, status, offset], () => {
    clearTimeout(debounce);
    serial++;
    loading.value = true;
    debounce = window.setTimeout(load, q.value ? 180 : 0);
  });
  function jump(k: CatalogMode, r?: CatalogRow) {
    located.value = "";
    if (r) scope.value = r;
    else {
      const next = { ...scope.value };
      const at = levels.indexOf(k);
      if (at < 4) delete next.package_id;
      if (at < 3) delete next.task_id;
      if (at < 2) delete next.job_id;
      if (!at) scope.value = {};
      else scope.value = next;
    }
    kind.value = k;
    q.value = "";
    status.value = "";
    offset.value = 0;
  }

  onUnmounted(() => {
    clearTimeout(debounce);
    serial++;
  });
  return {
    kind,
    scope,
    parents,
    index,
    noteMode,
    loadedKind,
    list,
    loading,
    q,
    status,
    total,
    offset,
    limit,
    pane,
    located,
    layerScope,
    jump,
    load,
  };
}
