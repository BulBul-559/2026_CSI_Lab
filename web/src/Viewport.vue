<script setup lang="ts">
import { onMounted, onBeforeUnmount, ref, watch } from "vue";
import * as T from "three";
import { OrbitControls } from "three/examples/jsm/controls/OrbitControls.js";
import { GLTFLoader } from "three/examples/jsm/loaders/GLTFLoader.js";
import { STLLoader } from "three/examples/jsm/loaders/STLLoader.js";
import { Box, Compass, Scan, Move3D } from "lucide-vue-next";
import type { Scene, Site, XYZ } from "./api";

const props = defineProps<{
  scene: Scene;
  sites: Site[];
  tx: Site[];
  draft: Site[];
  selected?: Site;
  height: number;
  surface: boolean;
  mode: string;
}>();
const emit = defineEmits<{ pick: [point: XYZ]; focus: [site: Site] }>();
const host = ref<HTMLDivElement>(),
  hint = ref(""),
  ready = ref(false),
  top = ref(false);
const world = new T.Scene(),
  camera = new T.OrthographicCamera(-8, 8, 6, -6, 0.01, 10000);
const group = new T.Group(),
  markers = new T.Group();
const centre = new T.Vector3(3, 1, -3);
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
  if (!disposed && renderer) renderer.render(world, camera);
}
function resize() {
  const el = host.value;
  if (!el || !renderer || !el.clientHeight) return;
  renderer.setSize(el.clientWidth, el.clientHeight, false);
  const aspect = el.clientWidth / el.clientHeight;
  camera.top = (span / 2) * Math.max(1, 1 / aspect);
  camera.bottom = -camera.top;
  camera.right = camera.top * aspect;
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
  if (!bounds.isEmpty()) {
    bounds.getCenter(centre);
    const size = bounds.getSize(new T.Vector3());
    span = Math.max(2, size.length() * 1.2);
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
  resize();
}
function markersFor(
  points: Site[],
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
    new T.MeshBasicMaterial({ color, depthTest: false }),
    points.length,
  );
  mesh.userData.points = points;
  mesh.renderOrder = tag === "selected" ? 6 : 4;
  const transform = new T.Matrix4();
  points.forEach((p, i) =>
    mesh.setMatrixAt(
      i,
      transform.makeTranslation(...vector(p.xyz_m).toArray()),
    ),
  );
  markers.add(mesh);
}
function plot() {
  drop(markers);
  const radius = Math.min(0.14, Math.max(0.035, span * 0.005));
  markersFor(props.sites, "#007c86", "rx", radius);
  markersFor(props.tx, "#ea6b1a", "tx", radius);
  markersFor(props.draft, "#5654e5", "draft", radius);
  if (props.selected)
    markersFor([props.selected], "#ea315e", "selected", radius * 1.35);
  if (props.draft.length > 1) {
    const line = new T.Line(
      new T.BufferGeometry().setFromPoints(
        props.draft.map((pt) => vector(pt.xyz_m)),
      ),
      new T.LineBasicMaterial({
        color: "#7476e6",
        depthTest: false,
        opacity: 0.65,
        transparent: true,
      }),
    );
    line.renderOrder = 2;
    markers.add(line);
  }
  render();
}
watch(() => [props.sites, props.tx, props.draft, props.selected], plot, {
  deep: true,
});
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
  const site = ray
    .intersectObjects(markers.children)
    .find((hit) => hit.instanceId !== undefined);
  if (site && props.mode !== "measure") {
    emit("focus", site.object.userData.points[site.instanceId!]);
    return;
  }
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
onMounted(async () => {
  try {
    renderer = new T.WebGLRenderer({ antialias: true, alpha: true });
    renderer.setPixelRatio(Math.min(2, devicePixelRatio));
    host.value!.append(renderer.domElement);
    controls = new OrbitControls(camera, renderer.domElement);
    controls.addEventListener("change", render);
    controls.maxPolarAngle = Math.PI * 0.49;
    world.add(new T.HemisphereLight(0xffffff, 0xc3cdd5, 2), group, markers);
    const sun = new T.DirectionalLight(0xfffdf9, 2);
    sun.position.set(-5, 12, 6);
    world.add(sun);
    const grid = new T.GridHelper(100, 100, 0x95abba, 0xd2dce3);
    grid.position.y = props.scene.frame.ground_z_m - 0.002;
    world.add(grid);
    observer = new ResizeObserver(resize);
    observer.observe(host.value!);
    fit();
    plot();
    await model();
    if (!disposed) {
      fit();
      plot();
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
defineExpose({ fit });
</script>
<template>
  <div
    class="viewport"
    :aria-busy="!ready && !hint"
    ref="host"
    @pointerdown="(e) => (down = [e.clientX, e.clientY])"
    @pointerup="clicked"
  >
    <div class="floating tools" @pointerdown.stop @pointerup.stop>
      <button :class="{ on: !top }" @click="fit(false)"><Box />三维</button
      ><button :class="{ on: top }" @click="fit(true)"><Compass />俯视</button
      ><button @click="fit(top)" title="适应视图"><Scan /></button>
    </div>
    <div v-if="hint" class="hint">{{ hint }}</div>
    <div class="floating legend">
      <span><i />Rx</span><span><i />Tx</span><span><i />待保存</span>
    </div>
    <div class="xyz"><Move3D />X 北 · Y 东 · Z 上 <span>m</span></div>
  </div>
</template>
