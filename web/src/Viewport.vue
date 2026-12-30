<script setup lang="ts">
import { dark } from "./theme";
import { onMounted, onBeforeUnmount, ref, shallowRef, watch } from "vue";
import * as T from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { Box, Compass, Scan, Move3D } from "lucide-vue-next";
import type { Scene, Site, XYZ } from "./api";
import { focusColor, txColor, type MapLabel, type MapSite } from "./mapModel";

const props = withDefaults(
  defineProps<{
    scene: Scene;
    sites?: MapSite[];
    tx?: MapSite[];
    draft?: Site[];
    picks?: XYZ[];
    pickNames?: string[];
    marked?: Site[];
    labels?: MapLabel[];
    neighbours?: { xyz_m: XYZ; code: string; kind: "previous" | "next" }[];
    paths?: { points: XYZ[]; color: string }[];
    selected?: Site;
    height?: number;
    surface?: boolean;
    mode?: string;
    externalControls?: boolean;
    overhead?: boolean;
  }>(),
  {
    sites: () => [],
    tx: () => [],
    draft: () => [],
    picks: () => [],
    marked: () => [],
    labels: () => [],
    paths: () => [],
    height: 0,
    mode: "inspect",
  },
);
const guides = shallowRef<
  { x: number; y: number; code: string; kind: string }[]
>([]);
const pins = shallowRef<
  (MapLabel & { x: number; y: number; dy: number; dx: number; width: number })[]
>([]);
const emit = defineEmits<{ pick: [point: XYZ]; focus: [site: Site] }>();
const host = ref<HTMLDivElement>(),
  toolbar = ref<HTMLDivElement>(),
  hint = ref(""),
  ready = ref(false),
  top = ref(props.overhead);
const world = new T.Scene(),
  camera = new T.OrthographicCamera(-8, 8, 6, -6, 0.01, 10000);
const group = new T.Group(),
  highlights = new T.Group(),
  markers = new T.Group();
const centre = new T.Vector3(3, 1, -3);
const extent = new T.Vector2(12, 12);
const ray = new T.Raycaster();
let controls: OrbitControls,
  renderer: T.WebGLRenderer,
  observer: ResizeObserver,
  span = 12,
  down = [0, 0],
  disposed = false;
const abort = new AbortController();
const vector = ([x, y, z]: XYZ) => new T.Vector3(y, z, -x);
const orientation = new T.Matrix4().set(
  0,
  1,
  0,
  0,
  0,
  0,
  1,
  0,
  -1,
  0,
  0,
  0,
  0,
  0,
  0,
  1,
);
function drop(o: T.Object3D) {
  o.traverse((c) => {
    if (c instanceof T.Mesh || c instanceof T.Line) {
      if (c instanceof T.InstancedMesh) c.dispose();
      c.geometry.dispose();
      for (const material of [c.material].flat()) {
        for (const key of Object.values(material))
          if (key instanceof T.Texture) key.dispose();
        material.dispose();
      }
    }
  });
  o.clear();
}
function render() {
  if (disposed || !renderer) return;
  renderer.render(world, camera);
  // Only the active labels are DOM elements. Dense point clouds are instanced.
  const labels = [...props.labels];
  const start = Math.max(0, props.picks.length - 48);
  for (let i = start; i < props.picks.length; i++) {
    const xyz_m = props.picks[i];
    const text = props.pickNames?.[i] ?? String(i + 1);
    labels.push({ xyz_m, text, color: "var(--map-pick)" });
  }
  if (props.selected && props.mode !== "inspect") {
    labels.push({ xyz_m: props.selected.xyz_m, text: props.selected.code });
  }
  const drawn: typeof pins.value = [];
  const { clientWidth: w, clientHeight: h } = renderer.domElement;
  guides.value = (props.neighbours ?? []).flatMap(({ xyz_m, code, kind }) => {
    const p = vector(xyz_m).project(camera);
    return Math.abs(p.x) <= 1 && Math.abs(p.y) <= 1
      ? [{ x: ((1 + p.x) * w) / 2, y: ((1 - p.y) * h) / 2, code, kind }]
      : [];
  });
  const bar = toolbar.value;
  const barRight = bar ? bar.offsetLeft + bar.offsetWidth + 4 : 0;
  const barBottom = bar ? bar.offsetTop + bar.offsetHeight + 13 : 0;
  const labelBottom =
    h - (props.externalControls ? 12 : props.mode === "inspect" ? 40 : 12);
  const offsets = Array.from(
    { length: Math.ceil(h / 24) },
    (_, i) => (i % 2 === 0 ? -1 : 1) * (21 + 24 * Math.floor(i / 2)),
  );
  for (const label of labels) {
    const p = vector(label.xyz_m).project(camera);
    if (Math.abs(p.x) > 1 || Math.abs(p.y) > 1) continue;
    const x = ((p.x + 1) * w) / 2;
    const y = ((1 - p.y) * h) / 2;
    const width = Math.min(120, 16 + label.text.length * 9);
    const anchor = Math.max(width / 2 + 3, Math.min(w - width / 2 - 3, x));
    // Shift labels, not the actual markers. Attach a leader if two labels
    // would overlap or the pin would fall outside the viewport.
    const avoidBar = anchor - width / 2 < barRight;
    let dy =
      Math.min(labelBottom, Math.max(avoidBar ? barBottom : 12, y - 21)) - y;
    for (const offset of offsets) {
      if (y + offset < 12 || y + offset > labelBottom) continue;
      if (avoidBar && y + offset < barBottom) continue;
      if (
        drawn.some(
          (t) =>
            Math.abs(t.y + t.dy - y - offset) < 23 &&
            Math.abs(t.x + t.dx - anchor) < (width + t.width) / 2,
        )
      )
        continue;
      dy = offset;
      break;
    }
    drawn.push({ ...label, x, y, dx: anchor - x, dy, width });
  }
  pins.value = drawn;
}
function resize() {
  const el = host.value;
  if (!el || !renderer || !el.clientHeight || !el.clientWidth) return;
  renderer.setSize(el.clientWidth, el.clientHeight, false);
  // Fit the projected model, allowing space for the toolbar and pin labels.
  const width = el.clientWidth;
  const height = el.clientHeight;
  const unit = Math.max(
    extent.x / Math.max(width - 92, width * 0.6),
    extent.y /
      Math.max(height - (props.externalControls ? 70 : 118), height * 0.52),
  );
  camera.top = (height * unit) / 2;
  camera.bottom = -camera.top;
  camera.right = (width * unit) / 2;
  camera.left = -camera.right;
  camera.updateProjectionMatrix();
  render();
}
function fit(overhead = false) {
  if (!controls || disposed) return;
  top.value = overhead;
  const bounds = new T.Box3().setFromObject(group);
  for (const item of [...props.sites, ...props.tx, ...props.draft])
    bounds.expandByPoint(vector(item.xyz_m));
  for (const p of props.picks) bounds.expandByPoint(vector(p));
  if (props.externalControls) {
    for (const p of [...props.labels, ...(props.neighbours ?? [])])
      bounds.expandByPoint(vector(p.xyz_m));
  }
  if (!bounds.isEmpty()) {
    bounds.getCenter(centre);
    const size = bounds.getSize(new T.Vector3());
    span = Math.max(2, size.length() * 1.2);
  } else {
    centre.set(3, 1, -3);
    span = 12;
  }
  camera.position
    .copy(centre)
    .add(
      (overhead
        ? new T.Vector3(0, 1, 0)
        : new T.Vector3(0.95, 1.2, 1.4)
      ).multiplyScalar(span),
    );
  camera.up.set(0, overhead ? 0 : 1, overhead ? -1 : 0);
  camera.zoom = 1;
  camera.lookAt(centre);
  controls.target.copy(centre);
  controls.enableRotate = !overhead;
  controls.update();
  if (bounds.isEmpty()) extent.set(12, 12);
  else {
    const size = bounds.getSize(new T.Vector3());
    // Projection width of an axis-aligned box along a world-space camera axis.
    const project = (x: number, y: number) => {
      const a = new T.Vector3(x, y, 0).applyQuaternion(camera.quaternion);
      return Math.max(
        2,
        Math.abs(a.x) * size.x +
          Math.abs(a.y) * size.y +
          Math.abs(a.z) * size.z,
      );
    };
    extent.set(project(1, 0), project(0, 1));
  }
  resize();
  plot();
}
// Three.js needs actual sRGB values. Resolve each CSS variable once per theme,
// not once per instance in a large sampling grid.
const colors = new Map<string, string>();
function swatch(value: string) {
  if (!value.startsWith("var(")) return value;
  if (!colors.has(value)) {
    const css = getComputedStyle(document.documentElement);
    colors.set(value, css.getPropertyValue(value.slice(4, -1)).trim());
  }
  return colors.get(value)!;
}
function markersFor(
  points: MapSite[],
  color: string,
  tag: string,
  radius: number,
) {
  if (!points.length) return;
  const geometry =
    tag === "tx"
      ? new T.OctahedronGeometry(radius * 1.7)
      : new T.SphereGeometry(radius, 10, 7);
  const mesh = new T.InstancedMesh(
    geometry,
    new T.MeshBasicMaterial({
      depthTest: false,
      depthWrite: false,
      transparent: true,
    }),
    points.length,
  );
  // A selected point has a larger halo behind it. The centre remains the
  // status colour, even while a run is in progress.
  mesh.renderOrder =
    tag === "marked" ? 2 : tag === "selected" ? 3 : tag === "tx" ? 5 : 4;
  const transform = new T.Matrix4();
  const paint = new T.Color(swatch(color));
  points.forEach((p, i) => {
    mesh.setMatrixAt(
      i,
      transform.makeTranslation(...vector(p.xyz_m).toArray()),
    );
    mesh.setColorAt(
      i,
      tag === "rx" || tag === "tx" ? paint.set(swatch(p.tint || color)) : paint,
    );
  });
  (tag === "marked" ? highlights : markers).add(mesh);
}
function path(points: XYZ[], color: string) {
  if (points.length < 2) return;
  const line = new T.Line(
    new T.BufferGeometry().setFromPoints(points.map(vector)),
    new T.LineBasicMaterial({
      color: swatch(color),
      depthTest: false,
      depthWrite: false,
      opacity: 0.82,
      transparent: true,
    }),
  );
  line.renderOrder = 2;
  markers.add(line);
}
function markerRadius() {
  const density = Math.sqrt(
    Math.max(props.sites.length, props.tx.length, props.draft.length, 1),
  );
  const frame = 2 * Math.min(camera.top, camera.right);
  return (
    frame * Math.min(props.mode === "inspect" ? 0.013 : 0.005, 0.26 / density)
  );
}
function highlight() {
  drop(highlights);
  markersFor(props.marked, focusColor, "marked", markerRadius() * 1.65);
  render();
}
function plot() {
  drop(markers);
  const radius = markerRadius();
  markersFor(props.sites, focusColor, "rx", radius);
  markersFor(props.tx, txColor, "tx", radius);
  markersFor(props.draft, "var(--map-alt)", "draft", radius);
  if (props.selected)
    markersFor([props.selected], "var(--map-pick)", "selected", radius * 1.35);
  path(
    props.draft.map((p) => p.xyz_m),
    "var(--map-alt)",
  );
  path(props.picks, "var(--map-pick)");
  for (const p of props.paths) path(p.points, p.color);
  if (props.picks.length) {
    const picked = props.picks.map((xyz_m, i) => ({
      code: String(i + 1),
      xyz_m,
      reference: "",
    }));
    markersFor(picked, "var(--map-pick)", "selected", radius * 1.45);
  }
  highlight();
}
// A visit switch only changes its labels and selection halo. Keep the model,
// camera, tracks and potentially thousands of other point instances intact.
watch(() => [props.sites, props.tx, props.paths], plot);
watch(() => props.marked, highlight);
watch(() => [props.picks, props.pickNames, props.draft, props.selected], plot, {
  deep: true,
});
watch(() => [props.labels, props.neighbours], render);
async function model() {
  const { registration, model_asset_id } = props.scene;
  if (!model_asset_id || !registration) return;
  const res = await fetch("/api/v1/assets/" + model_asset_id + "/content", {
    signal: abort.signal,
  });
  if (!res.ok) throw Error("无法读取模型");
  const data = await res.arrayBuffer();
  const manager = new T.LoadingManager();
  manager.setURLModifier((url) => {
    if (url.startsWith("blob:")) return url;
    throw Error("模型包含外部资源");
  });
  let object: T.Object3D;
  if (res.headers.get("content-type") === "model/stl") {
    object = new T.Mesh(
      new STLLoader(manager).parse(data),
      new T.MeshStandardMaterial({ color: "#e4e9ee", side: T.DoubleSide }),
    );
  } else {
    object = (await new GLTFLoader(manager).parseAsync(data, "")).scene;
  }
  if (disposed) {
    drop(object);
    return;
  }
  const basis = new T.Matrix4()
    .fromArray(registration.model_to_project.flat())
    .transpose();
  group.matrix.copy(orientation).multiply(basis);
  group.matrixAutoUpdate = false;
  group.add(object);
  group.updateMatrixWorld(true);
}
function clicked(e: PointerEvent) {
  if (!renderer || !ready.value) return;
  if (
    Math.hypot(e.clientX - down[0], e.clientY - down[1]) > 4 ||
    e.button !== 0
  )
    return;
  const r = renderer.domElement.getBoundingClientRect();
  ray.setFromCamera(
    new T.Vector2(
      ((e.clientX - r.left) * 2) / r.width - 1,
      1 - ((e.clientY - r.top) * 2) / r.height,
    ),
    camera,
  );
  if (props.mode !== "measure" && props.mode !== "polyline") {
    // Screen-space hit testing matches the always-visible overlays and avoids
    // raycasting every triangle of thousands of instanced markers on mobile.
    let limit = (e.pointerType === "touch" ? 16 : 7) ** 2;
    let closest: Site | undefined;
    const p = new T.Vector3();
    for (const list of [props.draft, props.sites, props.tx]) {
      for (const site of list) {
        const [x, y, z] = site.xyz_m;
        p.set(y, z, -x).project(camera);
        const dx = ((1 + p.x) * r.width) / 2 + r.left - e.clientX;
        const dy = ((1 - p.y) * r.height) / 2 + r.top - e.clientY;
        const d = dx * dx + dy * dy;
        if (d < limit) {
          closest = site;
          limit = d;
        }
      }
    }
    if (closest) {
      emit("focus", closest);
      return;
    }
  }
  if (props.mode === "inspect") return;
  const point = props.surface
    ? ray.intersectObjects(group.children, true)[0]?.point
    : ray.ray.intersectPlane(
        new T.Plane(new T.Vector3(0, 1, 0), -props.height),
        new T.Vector3(),
      );
  if (point)
    emit(
      "pick",
      [-point.z, point.x, point.y].map((v) => Number(v.toFixed(4))) as XYZ,
    );
}
let grid: T.GridHelper;
function updateTheme() {
  colors.clear();
  if (!grid) return;
  grid.material.opacity = dark.value ? 0.16 : 0.56;
  plot();
}
watch(dark, updateTheme);
onMounted(async () => {
  try {
    renderer = new T.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(2, devicePixelRatio));
    host.value!.append(renderer.domElement);
    controls = new OrbitControls(camera, renderer.domElement);
    controls.addEventListener("change", render);
    controls.maxPolarAngle = Math.PI * 0.49;
    world.add(
      new T.HemisphereLight(0xffffff, 0xc3cdd5, 2),
      group,
      markers,
      highlights,
    );
    const sun = new T.DirectionalLight(0xfffdf9, 2);
    sun.position.set(-5, 12, 6);
    world.add(sun);
    grid = new T.GridHelper(
      100,
      100,
      swatch("var(--bupt-light)"),
      swatch("var(--map-grid)"),
    );
    grid.material.transparent = true;
    grid.material.opacity = dark.value ? 0.16 : 0.56;
    grid.material.depthWrite = false;
    grid.position.y = props.scene.frame.ground_z_m - 0.002;
    world.add(grid);
    observer = new ResizeObserver(resize);
    observer.observe(host.value!);
    fit(top.value);
    await model();
    if (!disposed) {
      fit(top.value);
      ready.value = true;
    }
  } catch (e) {
    hint.value = (e as Error).message;
  }
});
onBeforeUnmount(() => {
  disposed = true;
  abort.abort();
  observer?.disconnect();
  controls?.dispose();
  drop(world);
  renderer?.dispose();
});
defineExpose({ top, fit, fitCurrent: () => fit(top.value) });
</script>
<template>
  <div
    class="viewport"
    :aria-busy="!ready && !hint"
    ref="host"
    @pointerdown="(e) => (down = [e.clientX, e.clientY])"
    @pointerup="clicked"
  >
    <svg class="pinLinks" aria-hidden="true" v-if="pins.length">
      <g
        v-for="(p, i) in guides"
        :key="p.kind + i"
        :class="p.kind"
        :transform="'translate(' + p.x + ' ' + p.y + ')'"
      >
        <title>
          {{ p.kind === "previous" ? "上一站" : "下一站" }} · {{ p.code }}
        </title>
        <circle
          v-if="p.kind === 'previous'"
          r="5.5"
          fill="var(--panel)"
          stroke="var(--map-alt)"
          stroke-width="3"
        />
        <rect
          v-else
          x="-5"
          y="-5"
          width="10"
          height="10"
          rx="2"
          fill="var(--map-pick)"
          stroke="var(--panel)"
          stroke-width="1.5"
        />
      </g>
      <g v-for="(p, i) in pins" :key="i">
        <line
          :x1="p.x"
          :y1="p.y"
          :x2="p.x + p.dx"
          :y2="p.y + p.dy"
          :stroke="p.color || 'var(--map-pick)'"
        />
        <circle
          v-if="p.dot"
          :cx="p.x"
          :cy="p.y"
          r="4.5"
          :fill="p.color"
          stroke="var(--on-action)"
        />
      </g>
    </svg>
    <div
      v-for="(p, i) in pins"
      :key="i"
      class="mapLabel"
      :style="{
        left: p.x + 'px',
        top: p.y + 'px',
        transform:
          'translate(-50%,-50%) translate(' + p.dx + 'px,' + p.dy + 'px)',
        background: p.color,
      }"
    >
      {{ p.text }}
    </div>
    <div
      v-if="!externalControls"
      class="floating tools"
      ref="toolbar"
      @pointerdown.stop
      @pointerup.stop
    >
      <button type="button" :class="{ on: !top }" @click="fit(false)">
        <Box />三维</button
      ><button type="button" :class="{ on: top }" @click="fit(true)">
        <Compass />俯视</button
      ><button type="button" @click="fit(top)" title="适应视图">
        <Scan />
      </button>
    </div>
    <div v-if="hint" class="hint">{{ hint }}</div>
    <div v-if="!externalControls && mode !== 'inspect'" class="floating legend">
      <span><i />UE</span><span><i />BS</span><span><i />待保存</span>
    </div>
    <div
      v-if="!externalControls"
      class="xyz"
      :class="{ inspectAxis: mode === 'inspect' }"
    >
      <Move3D />X 北 · Y 东 · Z 上 <span>m</span>
    </div>
  </div>
</template>
<style scoped>
.xyz.inspectAxis {
  top: auto;
  bottom: 8px;
}
.pinLinks {
  position: absolute;
  inset: 0;
  width: 100%;
  height: 100%;
  pointer-events: none;
}
.mapLabel {
  position: absolute;
  pointer-events: none;
  border-radius: 5px;
  padding: 2px 6px;
  line-height: 16px;
  font-size: 12px;
  max-width: 120px;
  overflow: hidden;
  text-overflow: ellipsis;
  white-space: nowrap;
  background: var(--map-pick);
  color: var(--on-action);
  border: 1px solid var(--on-action);
  font-weight: 600;
  box-shadow: 0 1px 4px #20334533;
}
</style>
