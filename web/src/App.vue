<script setup lang="ts">
import { ref, onMounted, computed, defineAsyncComponent } from "vue";
import {
  Activity,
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
  action,
  busy,
  allPages,
  type Project,
  type Scene,
  type Operator,
} from "./api";
import SceneEditor from "./SceneEditor.vue";
import Terminals from "./Terminals.vue";
const Room = defineAsyncComponent(() => import("./Room.vue"));
const Jobs = defineAsyncComponent(() => import("./Jobs.vue"));
const Datasets = defineAsyncComponent(() => import("./Datasets.vue"));
const ConsolePage = defineAsyncComponent(() => import("./ConsolePage.vue"));
const route = ref(location.hash);
window.addEventListener("hashchange", () => {
  route.value = location.hash;
  error.value = "";
});
function observe() {
  location.hash = "#observe";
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
function selectVersion(e: Event) {
  localStorage.csiScene = (e.target as HTMLSelectElement).value;
  scene.value = scenes.value.find(
    (s) => s.scene_version_id === localStorage.csiScene,
  );
}
const form = ref(false),
  editor = ref(false),
  account = ref(false),
  people = ref<Operator[]>([]),
  newPerson = ref("");
const details = ref({ name: "", place: "", owner: "", description: "" });
const base = computed(() => "projects/" + project.value?.project_id);
async function setup() {
  who.value = await api("access/me");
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
  scene.value =
    scenes.value.find(
      (s) => s.scene_version_id === (sid || localStorage.csiScene),
    ) || scenes.value[0];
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
function save() {
  action(async () => {
    const p = await api<Project>("projects", details.value);
    projects.value.unshift(p);
    await select(p);
    form.value = false;
    editor.value = true;
  });
}
async function created(data: unknown) {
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
  const id = (evt.target as HTMLSelectElement).value;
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
  <header class="bar">
    <button class="brand" @click="home" aria-label="项目首页">
      <Activity /> CSI <strong>Lab</strong></button
    ><span class="divider"></span><span>静态信道采集</span>
    <div class="grow"></div>
    <button v-if="who" class="watchBtn" @click="observe">
      <Activity />观测
    </button>
    <span class="status"
      ><i /> PC-A · Hub{{ who?.open_access ? " · 免登录" : "" }}</span
    >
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
          <g stroke="#5a839c">
            <path
              d="M20 141 140 206 336 105 215 43Z M20 141V91L215 0 336 56V105 M140 206v-49l196-101M20 91l120 66"
            />
            <path
              stroke-dasharray="3 4"
              d="M215 0v43M20 163l120 66 196-101 M140 157 215 43"
            />
          </g>
          <g stroke="#38e0c3">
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
              <circle cy="-28" r="3.5" fill="#38e0c3" />
            </g>
          </g>
        </svg>
        <h2>从空间位置到信道样本</h2>
        <p>在同一个场景里规划发射位置和接收点列。</p>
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
  <template v-else>
    <ConsolePage
      v-if="/^#(observe|station\/[\da-f-]{36})$/.test(route)"
      :key="route"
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
      <nav class="bar">
        <button class="link" @click="home"><FolderOpen />项目</button
        ><ChevronRight /><strong>{{ project.name }}</strong
        ><span class="divider" />
        <select
          v-if="scenes.length"
          aria-label="场景版本"
          :value="scene?.scene_version_id"
          @change="selectVersion"
        >
          <option
            v-for="s in scenes"
            :key="s.scene_version_id"
            :value="s.scene_version_id"
          >
            V{{ s.revision_no }} · {{ s.description }}
          </option>
        </select>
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
            :disabled="busy"
            @click="planning = true"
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
        <button class="outline" @click="editor = true">
          <Plus /> 新建场景版本
        </button>
      </nav>
      <Datasets
        v-if="scene && planning === 'datasets'"
        :scene="scene"
        :key="scene.scene_version_id"
      />
      <Jobs
        v-else-if="scene && planning"
        :scene="scene"
        :key="scene.scene_version_id"
      />
      <Room v-else-if="scene" :scene="scene" :key="scene.scene_version_id" />
      <section v-else class="empty">
        <Box />
        <h2>为 {{ project.name }} 添加场景</h2>
        <p>导入房间模型，也可以从空白坐标系开始。</p>
        <button class="primary" @click="editor = true">建立场景</button>
      </section>
      <SceneEditor v-if="editor" :save="created" @close="editor = false" />
    </template>
  </template>
  <div v-if="form" class="overlay">
    <form class="dialog stack" @submit.prevent="save">
      <div class="row">
        <h2>新建项目</h2>
        <span class="grow" /><button type="button" @click="form = false">
          <X />
        </button>
      </div>
      <label
        >项目名称<input
          v-model="details.name"
          required
          placeholder="例如 静态信道定位实验"
      /></label>
      <label
        >地点<input
          v-model="details.place"
          required
          placeholder="例如 教四 115"
      /></label>
      <label>负责人<input v-model="details.owner" required /></label
      ><label>项目说明<textarea v-model="details.description" /></label
      ><button class="primary" :disabled="busy">创建项目</button>
    </form>
  </div>
  <div v-if="account && who" class="overlay">
    <div class="dialog stack">
      <div class="row">
        <h2>操作人</h2>
        <span class="grow" /><button @click="account = false"><X /></button>
      </div>
      <label
        >当前身份<select :value="who.operator_id" @change="switchOperator">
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
    </div>
  </div>
</template>
