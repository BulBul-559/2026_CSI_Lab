<script setup lang="ts">
import { ref, onMounted } from "vue";
import { Plus, Layers3, ChevronRight } from "lucide-vue-next";
import {
  action,
  api,
  busy,
  allPages,
  error,
  type Scene,
  type Site,
} from "./api";
import type { Device, Job, Task, Mode } from "./planning";
import JobEditor from "./JobEditor.vue";
import MatrixEditor from "./MatrixEditor.vue";
import StationTable from "./StationTable.vue";
const props = defineProps<{ scene: Scene }>();
const root = "scenes/" + props.scene.scene_version_id + "/";
const tx = ref<Site[]>([]),
  sites = ref<Site[]>([]),
  devices = ref<Device[]>([]),
  modes = ref<Mode[]>([]);
const jobs = ref<Job[]>([]),
  job = ref<Job>(),
  tasks = ref<Task[]>([]),
  task = ref<Task>();
const ready = ref(false);
const key = "job-" + props.scene.scene_version_id;
async function choose(j?: Job, id?: string) {
  const list = j
    ? (await api<{ items: Task[] }>("jobs/" + j.job_id + "/tasks")).items
    : [];
  jobs.value = (await api(root + "jobs")).items;
  job.value = jobs.value.find((v) => v.job_id === j?.job_id);
  tasks.value = list;
  task.value = list.find((t) => t.task_id === id) || list[0];
  localStorage.setItem(key, j?.job_id || "");
}
async function refresh() {
  await choose(job.value, task.value?.task_id);
}
async function init() {
  const [t, r, d, c, j] = await Promise.all([
    allPages<Site>(root + "tx-sites"),
    allPages<Site>(root + "locations"),
    api("devices"),
    api("capabilities"),
    api(root + "jobs"),
  ]);
  tx.value = t;
  sites.value = r;
  devices.value = d.items;
  modes.value = c.modes;
  const id = localStorage.getItem(key);
  await choose(j.items.find((x: Job) => x.job_id === id) || j.items[0]);
  ready.value = true;
}
onMounted(() => init().catch((e) => (error.value = e.message)));
</script>
<template>
  <main class="planning">
    <div class="flow">
      <h1>采集计划</h1>
      <span class="grow" />
      <select
        v-if="jobs.length"
        aria-label="任务组"
        class="compact"
        :value="job?.job_id || ''"
        :disabled="busy"
        @change="
          (e) =>
            action(() =>
              choose(
                jobs.find(
                  (j) => j.job_id === (e.target as HTMLSelectElement).value,
                ),
              ),
            )
        "
      >
        <option disabled value="">新建任务组</option>
        <option v-for="j in jobs" :key="j.job_id" :value="j.job_id">
          {{ j.name }}
        </option>
      </select>
      <button
        v-if="job"
        class="primary"
        :disabled="busy"
        @click="action(() => choose())"
      >
        <Plus />新建任务组
      </button>
    </div>
    <p v-if="!ready">读取计划…</p>
    <section v-else-if="!tx.length || !sites.length" class="empty">
      <Layers3 />
      <h2>请先在点位规划中保存发射点和接收点</h2>
    </section>
    <JobEditor
      v-else-if="!job"
      :root="root"
      :tx="tx"
      :devices="devices"
      :modes="modes"
      :saved="choose"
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
          <Plus />规划站次与任务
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
            >{{ tx.find((p) => p.tx_site_id === t.tx_site_id)?.code }} · CH
            {{ t.radio.channel }} · {{ t.radio.phy }}<br /><small
              >组合 {{ Number(t.combination.split(".")[2]) + 1 }} ·
              {{ t.active_plan_version_id ? "已发布" : "草稿" }}</small
            ></span
          ><span class="grow" /><ChevronRight />
        </button>
      </aside>
      <MatrixEditor
        v-if="!task"
        :key="job.job_id"
        :job="job"
        :tasks="tasks"
        :tx="tx"
        :sites="sites"
        :devices="devices"
        :modes="modes"
        :done="refresh"
      />
      <StationTable
        v-else
        :key="task.task_id + task.version"
        :task="task"
        :devices="devices"
        :refresh="refresh"
      />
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
.planning .flow {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 12px 20px;
}
.planning .paper {
  background: white;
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
  color: #a04014;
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
