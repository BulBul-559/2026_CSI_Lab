import { computed, reactive, ref } from "vue";
import { api, allSites, type XYZ, type Site } from "./api";
import { pointCode } from "./pointOrder";

export type Role = "rx" | "tx";
type Tab = "saved" | "draft";

export function siteId(site: Site) {
  return site.location_id ?? site.tx_site_id;
}
function fields(p: Site) {
  if (!p.code.trim() || !p.xyz_m.every(Number.isFinite))
    throw Error("请填写点名和完整的三维坐标");
  return {
    code: p.code.trim(),
    xyz_m: p.xyz_m,
    reference: p.reference,
    note: p.note ?? "",
  };
}

// One instance per role. The inputs, preview, selection and list cursor all
// survive switching UE/BS; no point is shared across jobs.
export function usePlannedSites(root: string, role: Role) {
  const url = root + (role === "tx" ? "tx-sites" : "locations");
  const name = role === "tx" ? "BS 基站" : "UE 终端";
  const prefix = role === "tx" ? "B" : "U";
  const picker = reactive({
    mode: "grid",
    height: 1.2,
    surface: false,
    corner: 0,
    corners: [
      [1, 3, 1.2],
      [4, 5, 1.2],
    ] as XYZ[],
    step: [1, 1, 0.5] as XYZ,
    cornerPicked: [false, false],
    point: [0, 0, 1.2] as XYZ,
    pointPicked: false,
    path: [] as XYZ[],
    measure: [] as XYZ[],
    pathStep: 0.5,
    csv: "code,x,y,z\n",
    unit: "m",
    append: false,
  });
  const queue = computed(() =>
    picker.mode === "measure" ? picker.measure : picker.path,
  );
  const picks = computed(() => {
    switch (picker.mode) {
      case "grid":
        return picker.corners.filter(
          (p, i) => picker.cornerPicked[i] && p.every(Number.isFinite),
        );
      case "manual":
        return picker.pointPicked && picker.point.every(Number.isFinite)
          ? [picker.point]
          : [];
      case "polyline":
      case "measure":
        return queue.value;
      default:
        return [];
    }
  });
  function pick(point: XYZ) {
    if (picker.mode === "grid") {
      picker.corners[picker.corner] = point;
      picker.cornerPicked[picker.corner] = true;
      picker.corner = 1 - picker.corner;
    } else if (picker.mode === "manual") {
      picker.point = point;
      picker.pointPicked = true;
    } else if (picker.mode === "measure" || picker.mode === "polyline") {
      queue.value.push(point);
    }
  }

  const saved = ref<Site[]>([]),
    draft = ref<Site[]>([]);
  const tab = ref<Tab>("saved"),
    page = ref(0),
    z = ref("");
  const showRoute = ref(false);
  const warning = ref("");
  const checked = reactive(new Set<Site>());
  const marked = computed(() => Array.from(checked));
  const selected = ref<Site>();
  const entries = computed(() =>
    tab.value === "saved" ? saved.value : draft.value,
  );
  const filtered = computed(() =>
    z.value === ""
      ? entries.value
      : entries.value.filter((p) => p.xyz_m[2] === Number(z.value)),
  );
  const pageSize = 30;
  const pageCount = computed(() =>
    Math.max(1, Math.ceil(filtered.value.length / pageSize)),
  );
  const segment = computed(() =>
    filtered.value.slice(page.value * pageSize, (page.value + 1) * pageSize),
  );

  function reset() {
    selected.value = undefined;
    checked.clear();
    page.value = 0;
  }
  function switchTab(next: Tab) {
    if (tab.value === next) return;
    tab.value = next;
    reset();
  }
  function focus(site: Site) {
    switchTab(siteId(site) ? "saved" : "draft");
    selected.value = site;
    const i = filtered.value.indexOf(site);
    if (i >= 0) page.value = Math.floor(i / pageSize);
  }

  let hash = "";
  let generation = 0;
  async function load() {
    const current = ++generation;
    const latest = await allSites(url);
    if (current !== generation) return;
    saved.value = latest.items;
    hash = latest.layout_hash;
    if (tab.value === "saved") reset();
  }
  async function preview() {
    const p = picker;
    const input =
      p.mode === "grid"
        ? {
            kind: "grid",
            corner_a_m: p.corners[0],
            corner_b_m: p.corners[1],
            step_xyz_m: p.step.map((v) =>
              v == null || String(v) === "" ? null : v,
            ),
          }
        : p.mode === "polyline"
          ? { kind: "polyline", vertices_m: p.path, step_m: p.pathStep }
          : p.mode === "csv"
            ? { kind: "csv", unit: p.unit, content: p.csv }
            : { kind: "points", points: [{ code: "P", xyz_m: p.point }] };
    const result = await api(root + "plan-preview", input);
    const existing = p.append ? draft.value : [];
    const names = new Set([...saved.value, ...existing].map((s) => s.code));
    let n = saved.value.length + existing.length;
    if (result.points.length + n > 10000)
      throw Error("每类点位最多一万个，请调整布点范围或步长");
    const generated = result.points.map((s: Site) => {
      let code = s.code;
      if (input.kind !== "csv") {
        do {
          code = pointCode(prefix, ++n);
        } while (names.has(code));
      }
      names.add(code);
      return {
        code,
        xyz_m: s.xyz_m,
        reference: "天线中心",
        note: s.note || "",
      };
    });
    draft.value = [...existing, ...generated];
    warning.value = result.warnings.length
      ? "含重复访问，请按位置去重后保存，在计划中安排复访。"
      : "";
    tab.value = "draft";
    z.value = "";
    reset();
  }

  async function save() {
    if (!draft.value.length) return;
    const items = draft.value.map(fields);
    if (new Set(items.map((p) => p.code)).size !== items.length)
      throw Error("预览中有重复编号，请先修改");
    await api(url, { items });
    draft.value = [];
    warning.value = "";
    switchTab("saved");
    z.value = "";
    await load();
  }
  async function patch(
    updates: Site[] = [],
    deleted: Site[] = [],
    order: Site[] = [],
  ) {
    await api(
      url,
      {
        base_hash: hash,
        updates: updates.map((p) => ({ id: siteId(p), ...fields(p) })),
        delete_ids: deleted.map(siteId),
        order_ids: order.map(siteId),
      },
      "PATCH",
    );
    await load();
  }
  async function edit(site: Site) {
    await patch([site]);
    const updated = saved.value.find((p) => siteId(p) === siteId(site));
    if (updated) {
      z.value = "";
      focus(updated);
    }
  }
  async function remove(sites: Site[]) {
    const lastPage = page.value;
    if (tab.value === "saved") {
      await patch([], sites);
    } else {
      const deleting = new Set(sites);
      draft.value = draft.value.filter((p) => !deleting.has(p));
      if (!draft.value.length) warning.value = "";
      reset();
    }
    page.value = Math.min(lastPage, pageCount.value - 1);
  }
  async function reorder(next: Site[]) {
    if (tab.value === "saved") {
      const current = new Map(saved.value.map((p) => [siteId(p), p.code]));
      const changed = next.filter((p) => current.get(siteId(p)) !== p.code);
      await patch(changed, [], next);
      showRoute.value = true;
    } else {
      draft.value = next;
      reset();
    }
    z.value = "";
  }
  return reactive({
    role,
    name,
    prefix,
    fingerprint: () => hash,
    picker,
    queue,
    picks,
    pick,
    saved,
    draft,
    showRoute,
    tab,
    page,
    pageCount,
    z,
    selected,
    checked,
    marked,
    entries,
    segment,
    filtered,
    warning,
    switchTab,
    focus,
    reset,
    load,
    preview,
    save,
    edit,
    remove,
    reorder,
  });
}
export type PlannedSites = ReturnType<typeof usePlannedSites>;
