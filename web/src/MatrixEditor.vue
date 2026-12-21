<script setup lang="ts">
import { computed, ref, watch } from "vue";
import { api, action, busy, type Site, type Scene } from "./api";
import MatrixMap from "./MatrixMap.vue";
import {
  directionName,
  legs,
  type Job,
  type Task,
  type Capabilities,
  type Estimate,
  type Device,
} from "./planning";
const props = defineProps<{
  scene: Scene;
  job: Job;
  sites: Site[];
  tx: Site[];
  devices: Device[];
  capabilities: Capabilities;
  tasks: Task[];
  done: (id: string) => Promise<void>;
}>();
const { scope } = props.job;
const group = ref(0),
  count = ref(100),
  settle = ref(3);
const receivers = computed(() => scope.device_sets[group.value].rx);
const limit = computed(() => props.capabilities.count_limit);
const paths = ref<Record<string, string>>({}),
  selected = ref<string[]>([]);
const transmitters = computed(() => {
  const ids = new Set(
    selected.value.map((v) => scope.tx_site_ids[Number(v.split(".")[0])]),
  );
  return props.tx.filter((p) => ids.has(p.tx_site_id!));
});
const result = ref<Estimate>();
const byName = new Map(props.sites.map((p) => [p.code, p.location_id!]));
const sample = ref<{
  combinations: string[];
  stations: unknown[];
  capture: object;
  plan_input: object;
}>();
function reset() {
  // The layout API stores the planner's visit order independently of the
  // name, including custom prefixes or numbers beyond 999.
  const fixed = receivers.value.filter((r) => r.movement === "fixed");
  const movable = props.sites.slice(fixed.length).map((p) => p.code);
  const moving = receivers.value.filter((r) => r.movement === "moving");
  const n = moving.length;
  paths.value = {};
  for (const r of fixed)
    paths.value[r.role] = props.sites[fixed.indexOf(r)]?.code || "";
  for (const r of moving)
    paths.value[r.role] = movable
      .filter((_, i) => i % n === moving.indexOf(r))
      .join("\n");
  selected.value = [];
  scope.tx_site_ids.forEach((_, i) =>
    scope.radio_options.forEach((_, j) => {
      const code = [i, j, group.value].join(".");
      if (!props.tasks.some((t) => t.combination === code))
        selected.value.push(code);
    }),
  );
}
watch(group, reset, { immediate: true });
watch(
  [count, settle, group, paths, selected],
  () => {
    result.value = undefined;
  },
  { deep: true },
);
const rows = computed(() =>
  scope.tx_site_ids.flatMap((id, i) =>
    scope.radio_options.map((o, j) => {
      const key = [i, j, group.value].join(".");
      const row = result.value?.matrix.find((x) => x.combination === key);
      const extra = row?.error?.details;
      return {
        key,
        site: props.tx.find((p) => p.tx_site_id === id)?.code,
        signal:
          "CH " +
          o.channel +
          " · " +
          props.capabilities.modes.find((m) => m.mode_id === o.mode_id)?.phy,
        created: props.tasks.some((t) => t.combination === key),
        error: row?.error?.message,
        extra: extra?.limit
          ? " · " +
            extra.roles?.join("、") +
            " 上限 " +
            extra.limit +
            " 包，请减少包数或改用 USB"
          : "",
      };
    }),
  ),
);
function preview() {
  action(async () => {
    result.value = undefined;
    const routes = receivers.value.map((r) => {
      const list = paths.value[r.role]
        .split(/\r?\n/)
        .map((v) => v.trim())
        .filter(Boolean);
      if (!list.length || (r.movement === "fixed" && list.length !== 1))
        throw Error(r.role + " 请指定有效点位");
      const ids = list.map((code) => {
        const id = byName.get(code);
        if (!id) throw Error(r.role + " 未找到点位 " + code);
        return id;
      });
      return { ...r, ids };
    });
    const length = Math.max(...routes.map((r) => r.ids.length));
    if (routes.some((r) => r.movement === "moving" && r.ids.length !== length))
      throw Error("两台移动 UE 须逐行对应，点位数应相同");
    const stations = Array.from({ length }, (_, i) => ({
      rx: routes.map((r) => ({
        role: r.role,
        location_id: r.ids[r.movement === "fixed" ? 0 : i],
      })),
    }));
    const data = {
      stations,
      combinations: selected.value,
      capture: {
        target_count: count.value,
        settle_ms: Math.round(settle.value * 1000),
      },
      plan_input: { source: "ordered_codes" },
    };
    sample.value = data;
    result.value = await api<Estimate>(
      "jobs/" + props.job.job_id + "/task-preview",
      data,
    );
  });
}
function create() {
  action(async () => {
    const created = await api(
      "jobs/" + props.job.job_id + "/tasks",
      { ...sample.value, preview_hash: result.value!.preview_hash },
      "POST",
      props.job.version,
    );
    await props.done(created.items[0].task_id);
  });
}
</script>
<template>
  <form class="stack" @submit.prevent="preview">
    <fieldset :disabled="busy" class="paper stack">
      <div class="flow">
        <h2>站次布置 · {{ directionName(scope.direction) }}</h2>
        <span class="grow" /><button
          type="button"
          class="outline"
          @click="reset"
        >
          重置点列和组合
        </button>
      </div>
      <label
        >设备组合<select v-model.number="group">
          <option v-for="(set, i) in scope.device_sets" :value="i" :key="i">
            {{ i + 1 }} · BS
            {{ devices.find((d) => d.device_id === set.tx_device_id)?.label }}
            · UE
            {{
              set.rx
                .map(
                  (r) =>
                    devices.find((d) => d.device_id === r.device_id)?.label ??
                    r.role,
                )
                .join(" + ")
            }}
          </option>
        </select></label
      >
      <div class="pair">
        <label v-for="r in receivers" :key="r.role"
          >UE {{ r.role }} · {{ r.purpose === "reference" ? "参考" : "目标" }} ·
          {{ r.movement === "fixed" ? "固定位置" : "移动点列" }}
          <select
            v-if="r.movement === 'fixed'"
            v-model="paths[r.role]"
            required
          >
            <option v-for="p in sites" :key="p.location_id" :value="p.code">
              {{ p.code }}
            </option>
          </select>
          <textarea v-else rows="5" v-model="paths[r.role]" required />
        </label>
      </div>
      <small
        >移动点列每行一个点名，允许复访。多台 UE
        移动时每行对应同一站，默认将点位交替分给各 UE，请核实实际布置。</small
      >
      <MatrixMap
        :scene="scene"
        :tx="transmitters"
        :sites="sites"
        :receivers="receivers"
        v-model:paths="paths"
      />
      <div class="pair">
        <label
          >每站有效包数（每组）<input
            type="number"
            v-model.number="count"
            min="1"
            :max="limit"
            required /></label
        ><label
          >稳定等待 (秒)<input
            type="number"
            v-model.number="settle"
            min="0"
            step=".001"
            required
        /></label>
      </div>
      <small :class="{ issue: count > limit }" aria-live="polite">
        有线目标上限 {{ limit }} 包，无线缓存上限
        {{ capabilities.cache_limit }} 包。
        <template v-if="count > limit">请减少包数。</template>
        <template v-else-if="count > capabilities.cache_limit"
          >此任务需要有线接收。</template
        >
        <template v-else
          >{{
            receivers.length > 1 && scope.direction !== "UL"
              ? "下行按成功配对数计算。"
              : ""
          }}多收的有效包保留在原始记录中。</template
        >
      </small>
    </fieldset>
    <fieldset :disabled="busy" class="paper stack">
      <h2>选择任务</h2>
      <small>每个任务固定一个 BS。每站按以下顺序录制、回传，组间不配对。</small>
      <div class="flow">
        <span
          v-for="(leg, i) in legs(scope.device_sets[group], scope.direction)"
          :key="leg.label"
          class="stamp"
          >{{ i + 1 }} · {{ leg.label }} · {{ count
          }}{{ leg.rx.length > 1 ? "对" : "包" }}</span
        >
      </div>
      <label v-for="r in rows" :key="r.key" class="flow lined"
        ><input
          type="checkbox"
          v-model="selected"
          :value="r.key"
          :disabled="r.created"
        />BS {{ r.site }} · {{ r.signal }}<span class="grow" /><small
          v-if="r.created"
          >已生成</small
        ><span class="issue" v-else-if="r.error"
          >{{ r.error }}{{ r.extra }}</span
        ></label
      >
      <button class="outline" :disabled="!selected.length">预检所选任务</button>
    </fieldset>
    <div v-if="result" class="paper stack">
      <h2>
        预计 {{ result.tasks }} 个任务 · {{ result.stations }} 站 ·
        {{ result.items }} 条接收记录
      </h2>
      <p>
        {{ result.packages }} 组录制（Package） ·
        {{ result.events.toLocaleString() }} 个有效发射事件 ·
        稳定等待和理想发包共
        {{ ((result.tx_us / 1000 + result.settle_ms) / 1000).toFixed(1) }}
        秒，另需移动、补包和回传时间。
      </p>
      <p v-if="result.missing_required.length" class="issue">
        尚缺必采组合 {{ result.missing_required.join("、") }}
      </p>
      <p v-if="result.tasks !== selected.length" class="issue">
        请取消无效组合或修改参数后重新预检。
      </p>
      <button
        v-else
        type="button"
        class="primary"
        :disabled="busy || !!result.missing_required.length || !result.tasks"
        @click="create"
      >
        生成 {{ result.tasks }} 个任务草稿
      </button>
    </div>
  </form>
</template>
