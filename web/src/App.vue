<script setup lang="ts">
import ThemePicker from "./ThemePicker.vue";
import { ref, nextTick, onMounted, computed, defineAsyncComponent } from "vue";
import {
  Activity,
  LayoutDashboard,
  Database,
  Settings2,
  LockKeyhole,
  ListTree,
  ScanLine,
  Plus,
  X,
  ChevronRight,
  Box,
  FolderOpen,
  LogIn,
  UserRound,
  ArrowRight,
  Cable,
  ShieldCheck,
  RefreshCw,
} from "lucide-vue-next";
import {
  who,
  error,
  api,
  detectIQSupport,
  hubInfo,
  iqSupported,
  action,
  busy,
  allPages,
  backFromField,
  type Project,
  type Scene,
  type Operator,
} from "./api";
import type { CatalogMode, CatalogRow } from "./catalog";
const DataManager = defineAsyncComponent(() => import("./DataManager.vue"));
import type { Job } from "./planning";
const Management = defineAsyncComponent(() => import("./Management.vue"));
const Overview = defineAsyncComponent(() => import("./Overview.vue"));
const CoverageBoard = defineAsyncComponent(() => import("./CoverageBoard.vue"));
const VisitConsole = defineAsyncComponent(() => import("./VisitConsole.vue"));
import SceneEditor from "./SceneEditor.vue";
import Terminals from "./Terminals.vue";
declare const __CSI_BUILD__: {
  version: string;
  commit: string | null;
  builtAt: string;
};
const build = __CSI_BUILD__;
const builtAt = new Date(build.builtAt).toLocaleString("zh-CN", {
  hour12: false,
});
const Room = defineAsyncComponent(() => import("./Room.vue"));
const Jobs = defineAsyncComponent(() => import("./Jobs.vue"));
const Datasets = defineAsyncComponent(() => import("./Datasets.vue"));
const ConsolePage = defineAsyncComponent(() => import("./ConsolePage.vue"));
const IQReplay = defineAsyncComponent(() => import("./IQReplay.vue"));
const IQPlans = defineAsyncComponent(() => import("./IQPlans.vue"));
const IQQueue = defineAsyncComponent(() => import("./IQQueue.vue"));
const hash = ref(location.hash);
const route = computed(() =>
  hash.value === "#observe/iq" && !iqSupported.value ? "#observe" : hash.value,
);
window.addEventListener("hashchange", () => {
  hash.value = location.hash;
  error.value = "";
});
const mode = computed(() =>
  route.value === "#overview"
    ? "overview"
    : route.value === "#manage"
      ? "manage"
      : ["#observe", "#observe/iq"].includes(route.value)
        ? "observe"
        : "collect",
);
function go(next: string) {
  if (mode.value !== next || next === "collect")
    location.hash = next === "collect" ? "" : next;
}
const planning = ref<boolean | "datasets">(false);
const code = ref(""),
  terminal = ref("PC-A"),
  local = ref(
    location.hostname === "127.0.0.1" || location.hostname === "localhost",
  );
const loading = ref(true),
  projects = ref<Project[]>([]),
  project = ref<Project>(),
  scenes = ref<Scene[]>([]),
  scene = ref<Scene>();
const isLocal = local.value;
const jobs = ref<Job[]>([]);
const selectedJob = ref("");
const manager = ref<CatalogMode | "center">();
const taskChoice = ref("");
const planRefresh = ref(0);
type LayoutSnapshot = {
  tx: number;
  rx: number;
  drafts: number;
  rx_hash: string;
  tx_hash: string;
};
const room = ref<{ snapshot: () => Promise<LayoutSnapshot> }>();
const lock = ref<LayoutSnapshot>();
function enterPlan() {
  if (!currentJob.value) return;
  if (currentJob.value.layout_locked) {
    planning.value = true;
    return;
  }
  action(async () => {
    if (!room.value) {
      await import("./Room.vue");
      planning.value = false;
      await nextTick();
    }
    const view = await room.value?.snapshot();
    if (!view) throw Error("点位列表仍在加载，请稍后再试。");
    const listen =
      currentJob.value?.kind === "iq" &&
      currentJob.value.scope.source === "listen";
    if (!view.rx || (!listen && !view.tx))
      throw Error(
        listen
          ? "监听至少需要一个接收点。"
          : "请先保存至少一个 BS 基站点和一个 UE 终端点。",
      );
    if (view.drafts)
      throw Error("还有未保存的预览点，请先保存或移除后再锁定。");
    lock.value = view;
  });
}
function seal() {
  action(async () => {
    const j = currentJob.value!,
      snapshot = lock.value!;
    await api(
      "jobs/" + j.job_id + "/lock-layout",
      { rx_hash: snapshot.rx_hash, tx_hash: snapshot.tx_hash },
      "POST",
      j.version,
    );
    lock.value = undefined;
    await selectScene(scene.value, j.job_id);
    planning.value = true;
  });
}
async function refreshCatalog() {
  projects.value = await allPages<Project>("projects");
  if (!project.value) return;
  const p = projects.value.find(
    (x) => x.project_id === project.value?.project_id,
  );
  if (!p) {
    home();
    return;
  }
  const id = selectedJob.value;
  project.value = p;
  await selectScene(scene.value, id);
  if (id !== selectedJob.value) {
    planning.value = false;
    taskChoice.value = "";
  }
  planRefresh.value++;
}
function openRow(row: CatalogRow) {
  action(async () => {
    const p = await api<Project>("projects/" + row.project_id);
    await select(p, row.scene_version_id);
    if (row.job_id) switchJob(row.job_id);
    taskChoice.value = row.task_id || "";
    planRefresh.value++;
    planning.value = !!row.task_id;
    manager.value = undefined;
    location.hash = row.station_id ? "station/" + row.station_id : "";
  });
}
function returnToIQ(entry: {
  project_id: string;
  scene_version_id: string;
  job_id: string;
}) {
  action(async () => {
    const p = await api<Project>("projects/" + entry.project_id);
    await select(p, entry.scene_version_id);
    if (!jobs.value.some((j) => j.job_id === entry.job_id && j.kind === "iq"))
      throw Error("原 IQ Job 已不可用，请返回采集页。");
    switchJob(entry.job_id);
    planning.value = true;
    location.hash = "";
  });
}
const currentJob = computed(() =>
  jobs.value.find((j) => j.job_id === selectedJob.value),
);
const addingJob = ref(false);
const proposedName = ref("");
const copyLayout = ref(false);
const acquisition = ref<"csi" | "listen" | "scheduled">("csi");

async function selectScene(s: Scene | undefined, preferred?: string) {
  const available: Job[] = s
    ? (await api("scenes/" + s.scene_version_id + "/jobs")).items
    : [];
  const list = available.filter(
    (job) => job.kind !== "iq" || iqSupported.value,
  );
  const key = "job-" + s?.scene_version_id;
  const active =
    list.find((j) => j.job_id === (preferred || localStorage.getItem(key))) ||
    list[0];
  scene.value = s;
  jobs.value = list;
  selectedJob.value = active?.job_id || "";
  if (s) {
    localStorage.csiScene = s.scene_version_id;
    localStorage.setItem(key, selectedJob.value);
  }
}
function switchJob(id: string) {
  taskChoice.value = "";
  selectedJob.value = id;
  localStorage.setItem("job-" + scene.value!.scene_version_id, id);
  planning.value = false;
}
function switchScene(event: Event) {
  const id = (event.target as HTMLSelectElement).value;
  action(async () => {
    await selectScene(scenes.value.find((s) => s.scene_version_id === id));
    planning.value = false;
  });
}
function promptJob() {
  let num = 1;
  const names = new Set(jobs.value.map((j) => j.name));
  do {
    proposedName.value = "Job " + String(num++).padStart(2, "0");
  } while (names.has(proposedName.value));
  copyLayout.value = false;
  acquisition.value = "csi";
  addingJob.value = true;
}
function createJob() {
  action(async () => {
    if (!iqSupported.value && acquisition.value !== "csi")
      throw Error("当前 Hub 未确认支持 IQ，请刷新页面重新检查。");
    const data = await api(
      "scenes/" + scene.value!.scene_version_id + "/layouts",
      {
        name: proposedName.value,
        ...(acquisition.value === "csi"
          ? {}
          : { kind: "iq", source: acquisition.value }),
        copy_job_id: copyLayout.value ? currentJob.value?.job_id : undefined,
        copy_scene_points: copyLayout.value && !currentJob.value,
      },
    );
    await selectScene(scene.value, data.job_id);
    planning.value = false;
    addingJob.value = false;
  });
}
function jobChanged(j: Job) {
  jobs.value = jobs.value.map((old) => (old.job_id === j.job_id ? j : old));
}
const form = ref(false),
  editor = ref(false),
  account = ref(false),
  people = ref<Operator[]>([]),
  newPerson = ref("");
const details = ref({ name: "", place: "", owner: "", description: "" });
const base = computed(() => "projects/" + project.value?.project_id);
async function setup() {
  const [identity] = await Promise.all([
    api<Operator>("access/me"),
    detectIQSupport(),
  ]);
  who.value = identity;
  people.value = (await api("operators")).items;
  projects.value = await allPages("projects");
  const current = projects.value.find(
    (p) => p.project_id === localStorage.csiProject,
  );
  if (current) await select(current);
}
onMounted(async () => {
  await action(setup);
  if (!who.value && error.value === "请重新配对") error.value = "";
  loading.value = false;
});
function enter() {
  action(async () => {
    await api("access/" + (local.value ? "local" : "pair"), {
      name: terminal.value,
      code: code.value.trim(),
    });
    code.value = "";
    await setup();
  });
}
function home() {
  taskChoice.value = "";
  jobs.value = [];
  selectedJob.value = "";
  location.hash = "";
  planning.value = false;
  project.value = undefined;
  scene.value = undefined;
  scenes.value = [];
  localStorage.removeItem("csiProject");
}
async function select(p: Project, sid?: string) {
  const path = "projects/" + p.project_id;
  const [current, versions] = await Promise.all([
    api<Project>(path),
    api(path + "/scenes"),
  ]);
  project.value = current;
  localStorage.csiProject = current.project_id;
  scenes.value = versions.items;
  await selectScene(
    scenes.value.find(
      (s) => s.scene_version_id === (sid || localStorage.csiScene),
    ) || scenes.value[0],
  );
}
function add() {
  details.value = {
    name: "",
    place: "",
    owner: who.value?.display_name || "",
    description: "",
  };
  form.value = true;
}
async function initialize(data: object) {
  const p = await api<Project>("projects/initialize", {
    project: details.value,
    scene: data,
  });
  projects.value.unshift(p);
  await select(p);
  form.value = false;
}
async function created(data: object) {
  if (!project.value) return;
  const v = await api<Scene>(
    base.value + "/scenes",
    data,
    "POST",
    project.value.version,
  );
  await select(project.value, v.scene_version_id);
  planning.value = false;
  editor.value = false;
}
function switchOperator(evt: Event) {
  const select = evt.target as HTMLSelectElement;
  const id = select.value;
  // Keep showing the confirmed identity until the server accepts the switch.
  select.value = who.value?.operator_id ?? "";
  if (id === select.value) return;
  action(async () => {
    await api(
      "access/operator",
      { operator_id: id },
      "PUT",
      who.value?.version,
    );
    who.value = await api("access/me");
  });
}
function addPerson() {
  action(async () => {
    await api("operators", { display_name: newPerson.value });
    people.value = (await api("operators")).items;
    newPerson.value = "";
  });
}
</script>
<template>
  <header class="bar" :inert="!!manager">
    <button class="brand" @click="home" aria-label="项目首页">
      <Activity /> CSI <strong>Lab</strong></button
    ><span class="divider"></span>
    <div class="modeNav" v-if="who" aria-label="功能导航">
      <button :aria-pressed="mode === 'overview'" @click="go('overview')">
        <LayoutDashboard />总览
      </button>
      <button :aria-pressed="mode === 'collect'" @click="go('collect')">
        <ScanLine />采集
      </button>
      <button :aria-pressed="mode === 'observe'" @click="go('observe')">
        <Activity />观测
      </button>
      <button @click="manager = 'center'" aria-haspopup="dialog">
        <Database />数据
      </button>
      <button :aria-pressed="mode === 'manage'" @click="go('manage')">
        <Settings2 />管理
      </button>
    </div>
    <div class="grow"></div>
    <span class="status"
      ><i /> PC-A · Hub{{ who?.open_access ? " · 免登录" : "" }}</span
    >
    <ThemePicker />
    <button v-if="who" class="person" @click="account = true">
      <UserRound />{{ who.display_name }}
    </button>
  </header>
  <div v-if="error" class="toast" role="alert">
    {{ error }}<button aria-label="关闭提示" @click="error = ''"><X /></button>
  </div>
  <main v-if="loading">正在连接本机服务…</main>
  <main v-else-if="!who" class="entry">
    <div class="auth">
      <div class="blueprint">
        <div class="eyebrow">CSI LAB / 01</div>
        <svg
          viewBox="0 0 360 255"
          fill="none"
          stroke="currentColor"
          stroke-width="1.25"
          aria-hidden="true"
        >
          <g stroke="var(--bupt-light)">
            <path
              d="M20 141 140 206 336 105 215 43Z M20 141V91L215 0 336 56V105 M140 206v-49l196-101M20 91l120 66"
            />
            <path
              stroke-dasharray="3 4"
              d="M215 0v43M20 163l120 66 196-101 M140 157 215 43"
            />
          </g>
          <g stroke="var(--nav-mark)">
            <path d="M93 144l70-36 45 23 66-33" stroke-dasharray="5 4" />
            <g
              v-for="(p, i) in [
                [93, 144],
                [163, 108],
                [208, 131],
                [274, 98],
              ]"
              :key="i"
              :transform="'translate(' + p + ')'"
            >
              <ellipse rx="9" ry="5" />
              <ellipse rx="17" ry="9" opacity=".5" />
              <path d="M0 0v-28" />
              <circle cy="-28" r="3.5" fill="var(--nav-mark)" />
            </g>
          </g>
        </svg>
        <h2>从空间位置到信道样本</h2>
        <p>在同一个场景里规划 BS 基站位置和 UE 终端点列。</p>
      </div>
      <form @submit.prevent="enter" class="login stack">
        <div class="stamp"><Cable /> 连接工作台</div>
        <h1>{{ local ? "本机接入" : "终端配对" }}</h1>
        <label
          >终端名称<input v-model="terminal" required maxlength="100"
        /></label>
        <label
          >{{ local ? "启动引导码" : "配对码"
          }}<input
            type="password"
            autocomplete="one-time-code"
            v-model="code"
            required
            :placeholder="
              local ? '粘贴启动窗口中的一次性引导码' : '输入 PC-A 生成的配对码'
            "
        /></label>
        <button class="primary" :disabled="busy"><LogIn />进入工作台</button>
        <button
          v-if="isLocal"
          type="button"
          class="link"
          @click="local = !local"
        >
          {{ local ? "使用终端配对码" : "使用本机引导码" }}
        </button>
        <small><ShieldCheck /> 仅保存在你的 PC-A 上</small>
      </form>
    </div>
  </main>
  <div v-else :inert="!!manager" style="display: contents">
    <Management v-if="mode === 'manage'" />
    <Overview v-else-if="mode === 'overview'" />
    <CoverageBoard
      v-else-if="/^#coverage\/[\da-f-]{36}$/.test(route)"
      :key="route"
      :job-id="route.split('/')[1]"
    />
    <main v-else-if="/^#queue\/[\da-f-]{36}$/.test(route)" class="planning">
      <VisitConsole
        direct
        :key="route"
        :queue-id="route.split('/')[1]"
        @exit="backFromField('overview')"
      />
    </main>
    <IQReplay v-else-if="route === '#observe/iq'" />
    <IQQueue
      v-else-if="
        iqSupported &&
        /^#iq-queue\/[\da-f-]{36}(?:\/[\da-f-]{36}\/[\da-f-]{36})?$/.test(route)
      "
      :key="route"
      :job="route.split('/')[1]"
      :plan="route.split('/')[2]"
      :station="route.split('/')[3]"
      @exit="returnToIQ"
    />
    <ConsolePage
      v-else-if="/^#(observe|station\/[\da-f-]{36})$/.test(route)"
      :key="mode"
      :stationId="route.split('/')[1]"
    />
    <main v-else-if="!project" class="library">
      <div class="row">
        <div>
          <div class="eyebrow">WORKSPACE</div>
          <h1>采集项目</h1>
        </div>
        <span class="grow" /><button
          class="icon"
          title="刷新项目"
          @click="action(setup)"
        >
          <RefreshCw /></button
        ><button class="outline" @click="manager = 'projects'">
          <ListTree />项目管理</button
        ><button class="primary" @click="add"><Plus /> 新建项目</button>
      </div>
      <section v-if="!projects.length" class="empty">
        <FolderOpen />
        <h2>建立第一个采集项目</h2>
        <p>按实验环境管理模型、点位和采集任务。</p>
        <button class="outline" @click="add">开始建档 <ArrowRight /></button>
      </section>
      <div class="projects">
        <button
          v-for="p in projects"
          :key="p.project_id"
          class="project"
          @click="action(() => select(p))"
        >
          <span class="stamp"><Box /> {{ p.place }}</span>
          <h2>{{ p.name }}</h2>
          <p>{{ p.description }}</p>
          <div class="row">
            <UserRound />{{ p.owner }}<span class="grow" /><ChevronRight />
          </div>
        </button>
      </div>
    </main>
    <template v-else>
      <nav class="bar projectNav">
        <button class="link" @click="home"><FolderOpen />项目</button
        ><ChevronRight /><strong>{{ project.name }}</strong
        ><span class="divider" />
        <select
          v-if="scenes.length > 1"
          aria-label="历史项目场景"
          :value="scene?.scene_version_id"
          @change="switchScene"
        >
          <option
            v-for="s in scenes"
            :key="s.scene_version_id"
            :value="s.scene_version_id"
          >
            V{{ s.revision_no }} · {{ s.description }}
          </option>
        </select>
        <div class="jobTools" v-if="scene || jobs.length">
          <select
            v-if="jobs.length"
            aria-label="当前 Job"
            :value="selectedJob"
            :disabled="busy"
            @change="switchJob(($event.target as HTMLSelectElement).value)"
          >
            <option v-for="j in jobs" :key="j.job_id" :value="j.job_id">
              {{ j.name }}{{ j.kind === "iq" ? " · IQ" : ""
              }}{{ j.independent_layout ? "" : " · 旧版共享点位" }}
            </option>
          </select>
          <button
            v-if="scene"
            class="outline"
            :disabled="busy"
            @click="promptJob"
          >
            <Plus /> 新建 Job
          </button>
          <button v-if="scene" class="outline" @click="manager = 'jobs'">
            <ListTree />管理 Job
          </button>
        </div>
        <div class="grow" />
        <div class="switch" v-if="scene">
          <button
            :class="{ on: !planning }"
            :disabled="busy"
            @click="planning = false"
          >
            点位规划
          </button>
          <button
            :class="{ on: planning === true }"
            :disabled="busy || !currentJob"
            @click="enterPlan"
          >
            采集计划
          </button>
          <button
            :class="{ on: planning === 'datasets' }"
            :disabled="busy"
            @click="planning = 'datasets'"
          >
            数据集
          </button>
        </div>
      </nav>
      <template v-if="scene">
        <Datasets
          v-if="planning === 'datasets'"
          :scene="scene"
          :key="scene.scene_version_id + ':' + planRefresh"
        />
        <IQPlans
          v-else-if="iqSupported && planning && currentJob?.kind === 'iq'"
          :job="currentJob"
          :key="selectedJob + ':' + planRefresh"
          @changed="jobChanged"
        />
        <Jobs
          v-else-if="planning"
          :scene="scene"
          :job-id="selectedJob"
          :key="selectedJob + ':' + planRefresh"
          :preferred-task="taskChoice"
          @select="taskChoice = $event"
          @manage="manager = 'tasks'"
          @changed="jobChanged"
          @created="selectScene(scene, $event.job_id)"
        />
        <section v-if="!planning && !currentJob" class="empty">
          <h2>此场景暂无 Job</h2>
          <button class="primary" @click="promptJob">
            <Plus />创建第一个 Job
          </button>
        </section>
        <KeepAlive :max="2">
          <Room
            v-if="!planning && currentJob"
            ref="room"
            :locked="!!currentJob.layout_locked"
            :scene="scene"
            :job-id="selectedJob || undefined"
            :key="selectedJob + ':' + currentJob.layout_locked"
          />
        </KeepAlive>
      </template>
      <section v-else class="empty">
        <Box />
        <h2>为 {{ project.name }} 添加场景</h2>
        <p>导入房间模型，也可以从空白坐标系开始。</p>
        <button class="primary" @click="editor = true">建立场景</button>
      </section>
      <div v-if="addingJob && scene" class="overlay">
        <form class="dialog stack" @submit.prevent="createJob">
          <div class="row">
            <h2>新建 Job</h2>
            <span class="grow" /><button
              type="button"
              aria-label="关闭"
              @click="addingJob = false"
            >
              <X />
            </button>
          </div>
          <p>
            沿用「{{ project.name }}」的模型与坐标系。新 Job
            独立规划点位、设备和采集任务。
          </p>
          <div class="stamp">
            <Box />{{ scene.description }} ·
            {{ scene.model_asset_id ? "已关联项目模型" : "空白坐标系" }}
          </div>
          <label
            >Job 名称<input
              required
              maxlength="100"
              v-model.trim="proposedName"
          /></label>
          <label v-if="iqSupported"
            >采集类型
            <select v-model="acquisition">
              <option value="csi">CSI · 信道状态</option>
              <option value="listen">IQ · 频段监听</option>
              <option value="scheduled">IQ · 定时发射与接收</option>
            </select>
          </label>
          <small v-if="iqSupported && acquisition !== 'csi'"
            >{{
              acquisition === "listen"
                ? "只需布置接收点，可不设 BS。"
                : "为每个发射时隙选择 BS，接收端记录时域样本。"
            }}
            计划预览不会操作板卡。</small
          >
          <label class="inline"
            ><input type="checkbox" v-model="copyLayout" />复制「{{
              currentJob?.name || "原场景"
            }}」已保存的收发点位</label
          >
          <small>{{
            copyLayout
              ? "只复制点位和顺序，后续编辑互不影响。"
              : "从空布局开始，不需要重新上传模型。"
          }}</small>
          <button class="primary" :disabled="busy || !proposedName">
            创建并布点
          </button>
        </form>
      </div>
      <SceneEditor v-if="editor" :save="created" @close="editor = false" />
    </template>
  </div>
  <SceneEditor
    v-if="form"
    initializing
    :save="initialize"
    @close="form = false"
  >
    <div class="pair">
      <label
        >项目名称<input
          v-model.trim="details.name"
          required
          maxlength="160"
          placeholder="例如 静态信道定位实验"
      /></label>
      <label
        >地点<input
          v-model.trim="details.place"
          required
          maxlength="160"
          placeholder="例如 教四 115"
      /></label>
    </div>
    <label
      >负责人<input v-model.trim="details.owner" maxlength="160" required
    /></label>
    <label>项目说明<textarea v-model="details.description" rows="2" /></label>
  </SceneEditor>
  <div v-if="lock" class="overlay">
    <section class="dialog stack" role="dialog" aria-label="确认点位规划">
      <h2 class="row"><LockKeyhole />锁定「{{ currentJob?.name }}」的点位？</h2>
      <div class="stamp">
        {{ lock.tx }} 个 BS 基站点 · {{ lock.rx }} 个 UE 终端点
      </div>
      <p>
        进入采集计划后，所有点位和顺序都只能浏览，即使删除全部任务也不能解锁。之后仍可为已有点位追加任务。
      </p>
      <p v-if="!currentJob?.independent_layout">
        此旧版布局由同一场景的多个 Job 共用，锁定对它们同时生效。
      </p>
      <p>如需调整点位，可新建 Job 并复制当前点位。</p>
      <div class="row">
        <button :disabled="busy" @click="lock = undefined">继续布点</button
        ><span class="grow" /><button
          class="primary"
          :disabled="busy"
          @click="seal"
        >
          锁定并进入采集计划
        </button>
      </div>
    </section>
  </div>
  <DataManager
    v-if="manager"
    :initial="manager === 'center' ? 'projects' : manager"
    :expanded="manager === 'center'"
    :project="manager === 'center' ? undefined : project"
    :scene="scene"
    :job="currentJob"
    :refresh="refreshCatalog"
    @close="manager = undefined"
    @open="openRow"
  />
  <div v-if="account && who" class="overlay">
    <div class="dialog stack">
      <div class="row">
        <h2>操作人</h2>
        <span class="grow" /><button @click="account = false"><X /></button>
      </div>
      <label
        >当前身份<select
          :value="who.operator_id"
          :disabled="busy"
          @change="switchOperator"
        >
          <option
            v-for="p in people"
            :key="p.operator_id"
            :value="p.operator_id"
          >
            {{ p.display_name }}
          </option>
        </select></label
      >
      <form v-if="who.local" @submit.prevent="addPerson" class="row">
        <input v-model="newPerson" placeholder="新增操作人" required /><button
          class="outline"
          :disabled="busy"
        >
          添加
        </button>
      </form>
      <Terminals v-if="who.local && isLocal" />
      <section class="stack" aria-label="系统版本">
        <strong>工作台 v{{ build.version }}</strong>
        <small v-if="hubInfo">
          Hub v{{ hubInfo.version }} · 数据库结构 {{ hubInfo.schema }}
        </small>
        <small v-else>Hub 版本与数据库结构暂不可用</small>
        <small
          >网页构建于 {{ builtAt }} · Git {{ build.commit ?? "未记录" }}</small
        >
      </section>
    </div>
  </div>
</template>
