<script setup lang="ts">
import { ref, onMounted, computed, watch } from "vue";
import {
  Plus,
  Layers3,
  ChevronRight,
  ListTree,
  SlidersHorizontal,
  LockKeyhole,
  Route,
} from "lucide-vue-next";
import {
  action,
  api,
  busy,
  allPages,
  error,
  type Scene,
  type Site,
} from "./api";
import type { Device, Job, Task, Capabilities } from "./planning";
import TaskSettings from "./TaskSettings.vue";
import JobEditor from "./JobEditor.vue";
import MatrixEditor from "./MatrixEditor.vue";
import StationTable from "./StationTable.vue";
import JointQueue from "./JointQueue.vue";
const joint = ref(false);
const props = defineProps<{
  scene: Scene;
  jobId: string;
  preferredTask?: string;
}>();
const emit = defineEmits<{
  changed: [job: Job];
  created: [job: Job];
  select: [id: string];
  manage: [];
}>();
const root = props.jobId
  ? "jobs/" + props.jobId + "/"
  : "scenes/" + props.scene.scene_version_id + "/";
const tx = ref<Site[]>([]),
  sites = ref<Site[]>([]),
  devices = ref<Device[]>([]),
  capabilities = ref<Capabilities>();
const job = ref<Job>(),
  tasks = ref<Task[]>([]),
  task = ref<Task>();
const ready = ref(false),
  editing = ref(false);
const settings = ref(false);
const additions = ref<string[]>([]);
const extraTx = computed(() => {
  const used = new Set(job.value?.scope.tx_site_ids);
  return tx.value.filter((t) => !used.has(t.tx_site_id!));
});
watch(task, (t) => emit("select", t?.task_id || ""));
function extendTx() {
  action(async () => {
    const j = job.value!;
    await api(
      root + "extend-tx",
      { tx_site_ids: additions.value },
      "POST",
      j.version,
    );
    await loadJob();
    task.value = undefined;
    additions.value = [];
  });
}
async function createdTasks(id: string) {
  await loadJob(id);
}
const configured = computed(() => !!job.value?.scope.tx_site_ids.length);
const simpleSetup = computed(() => {
  const scope = job.value?.scope;
  if (!scope) return false;
  const options = scope.radio_options;
  return (
    !scope.required_combinations?.length &&
    !Object.keys(scope.exceptions ?? {}).length &&
    options.every(
      (o) => o.period_us === options[0].period_us && o.ltf === options[0].ltf,
    ) &&
    new Set(options.map((o) => o.channel + "." + o.mode_id)).size ===
      options.length
  );
});
async function loadJob(id?: string) {
  if (!props.jobId) return;
  const [current, list] = await Promise.all([
    api<Job>("jobs/" + props.jobId),
    api<{ items: Task[] }>(root + "tasks"),
  ]);
  job.value = current;
  tasks.value = list.items;
  task.value = list.items.find((t) => t.task_id === id) || list.items[0];
  emit("changed", current);
}
async function saved(j: Job) {
  if (!props.jobId) {
    emit("created", j);
    return;
  }
  await loadJob();
  editing.value = false;
}
async function refresh() {
  await loadJob(task.value?.task_id);
}
async function init() {
  const [t, r, d, c] = await Promise.all([
    allPages<Site>(root + "tx-sites"),
    allPages<Site>(root + "locations"),
    api("devices"),
    api<Capabilities>("capabilities"),
    loadJob(props.preferredTask),
  ]);
  tx.value = t;
  sites.value = r;
  devices.value = d.items;
  capabilities.value = c;
  ready.value = true;
}
onMounted(() => init().catch((e) => (error.value = e.message)));
</script>
<template>
  <main class="planning">
    <div class="flow">
      <h1>采集计划</h1>
      <span class="stamp"><LockKeyhole />点位已锁定</span>
      <span class="grow" />
      <button
        v-if="tasks.some((t) => t.active_plan_version_id)"
        :class="joint ? 'outline' : 'primary'"
        @click="joint = !joint"
        :disabled="busy"
        :aria-pressed="joint"
      >
        <Route />{{ joint ? "返回单任务" : "联合队列" }}
      </button>
      <button class="outline" @click="emit('manage')" :disabled="busy">
        <ListTree />管理任务与记录
      </button>
      <button
        v-if="configured && !tasks.length && simpleSetup"
        class="outline"
        :disabled="busy"
        @click="editing = !editing"
      >
        {{ editing ? "返回站次规划" : "修改采集配置" }}
      </button>
      <small v-else-if="configured && !tasks.length">
        当前包含自定义组合或多组参数。如需重新配置，请新建 Job 并复制点位。
      </small>
    </div>
    <p v-if="!ready || !capabilities">读取计划…</p>
    <section v-else-if="!tx.length || !sites.length" class="empty">
      <Layers3 />
      <h2>请先在点位规划中保存发射点和接收点</h2>
    </section>
    <JobEditor
      v-else-if="!job || !configured || editing"
      :scene="scene"
      :job="job"
      :root="root"
      :tx="tx"
      :devices="devices"
      :modes="capabilities.modes"
      :saved="saved"
    />
    <JointQueue
      v-else-if="joint"
      :key="jobId"
      :job-id="jobId"
      :tasks="tasks"
      :sites="tx"
    />
    <div v-else class="taskgrid">
      <aside class="paper">
        <div class="row">
          <h2>{{ job.name }}</h2>
          <span class="grow" />{{ tasks.length }} 项
        </div>
        <button
          class="task"
          :class="{ on: !task }"
          @click="task = undefined"
          :disabled="busy"
        >
          <Plus />新增任务
        </button>
        <button
          class="task"
          v-for="t in tasks"
          :key="t.task_id"
          :class="{ on: t === task }"
          @click="task = t"
          :disabled="busy"
        >
          <span
            ><strong v-if="t.name">{{ t.name }}<br /></strong
            >{{ tx.find((p) => p.tx_site_id === t.tx_site_id)?.code }} · CH
            {{ t.radio.channel }} · {{ t.radio.phy }}<br /><small
              >组合 {{ Number(t.combination.split(".")[2]) + 1 }} ·
              {{ t.active_plan_version_id ? "已发布" : "草稿" }}</small
            ></span
          ><span class="grow" /><ChevronRight />
        </button>
      </aside>
      <div v-if="!task" class="stack">
        <section v-if="extraTx.length" class="paper stack">
          <h2>追加发射点</h2>
          <p>勾选尚未纳入采集计划的发射点。已有任务和采集记录保持不变。</p>
          <div class="flow">
            <label class="inline" v-for="p in extraTx" :key="p.tx_site_id"
              ><input
                type="checkbox"
                v-model="additions"
                :value="p.tx_site_id"
              />{{ p.code }}<small>{{ p.xyz_m.join(" / ") }} m</small></label
            >
          </div>
          <button
            class="outline"
            :disabled="busy || !additions.length"
            @click="extendTx"
          >
            <Plus />添加到任务选择
          </button>
        </section>
        <MatrixEditor
          :scene="scene"
          :key="job.job_id + job.version"
          :job="job"
          :tasks="tasks"
          :tx="tx"
          :sites="sites"
          :devices="devices"
          :capabilities="capabilities"
          :done="createdTasks"
        />
      </div>
      <div class="stack" v-else>
        <div class="row">
          <b
            >{{
              task.name ||
              tx.find((t) => t.tx_site_id === task?.tx_site_id)?.code
            }}
            · {{ task.radio.phy }}</b
          >
          <span class="grow" /><button class="outline" @click="settings = true">
            <SlidersHorizontal />修改任务参数
          </button>
        </div>
        <TaskSettings
          v-if="settings"
          :key="task.task_id"
          :task="task"
          :tx="tx"
          :devices="devices"
          :capabilities="capabilities"
          :done="refresh"
          @close="settings = false"
        />
        <StationTable
          :key="task.task_id + task.version"
          :task="task"
          :devices="devices"
          :refresh="refresh"
        />
      </div>
    </div>
  </main>
</template>
<style>
.planning {
  display: grid;
  gap: 24px;
  padding-top: 30px;
  min-width: 0;
  grid-template-columns: minmax(0, 1fr);
}
.taskgrid > .stack {
  min-width: 0;
  overflow-wrap: anywhere;
  grid-template-columns: minmax(0, 1fr);
}
.planning .flow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 20px;
}
.taskgrid > .stack > .row {
  flex-wrap: wrap;
}
.planning .paper {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 22px;
  min-width: 0;
  margin: 0;
  overflow-wrap: anywhere;
}
.planning .lined {
  border-top: 1px solid var(--line);
  padding-top: 14px;
}
.planning .compact {
  width: auto;
  max-width: 100%;
}
.planning .issue {
  color: var(--warm);
}
.taskgrid {
  display: grid;
  grid-template-columns: 290px minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}
.planning .task {
  margin-top: 12px;
  width: 100%;
  text-align: left;
  justify-content: start;
  white-space: normal;
}
.planning a {
  display: inline-flex;
  align-items: center;
  color: var(--accent);
  gap: 6px;
}
.planning a svg {
  width: 16px;
}
.planning input[type="checkbox"] {
  accent-color: var(--accent);
}
@media (max-width: 850px) {
  .taskgrid {
    grid-template-columns: minmax(0, 1fr);
  }
  .planning .paper {
    padding: 16px;
  }
  .planning .pair {
    grid-template-columns: minmax(0, 1fr);
  }
}
</style>
