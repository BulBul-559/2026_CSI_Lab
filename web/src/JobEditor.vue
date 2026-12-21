<script setup lang="ts">
import { ref, computed } from "vue";
import { Plus, Trash2 } from "lucide-vue-next";
import { api, action, busy, type Site, type Scene } from "./api";
import {
  compatible,
  directionNames,
  legs,
  type Job,
  type Setup,
  type Mode,
  type Device,
  type Direction,
} from "./planning";
import TxMap from "./TxMap.vue";
import ConnectionHint from "./ConnectionHint.vue";
const props = defineProps<{
  root: string;
  scene: Scene;
  job?: Job;
  tx: Site[];
  devices: Device[];
  modes: Mode[];
  saved: (j: Job) => Promise<void>;
}>();
const name = ref(props.job?.name || ""),
  sites = ref(props.tx.map((s) => s.tx_site_id!));
const period = ref(10),
  ltf = ref("auto"),
  signals = ref(["11.4"]);
const groups = computed(() =>
  [...new Set(props.modes.map((m) => m.channel))].map((c) => ({
    c,
    modes: props.modes.filter((m) => m.channel === c),
  })),
);
const sets = ref<Setup[]>([]);
const direction = ref<Direction>(props.job?.scope.direction || "DL");
const bases = computed(() => compatible(props.devices, "BS", direction.value));
const terminals = computed(() =>
  compatible(props.devices, "UE", direction.value),
);
function remaining(set: Setup) {
  return terminals.value.filter(
    (d) =>
      d.device_id !== set.tx_device_id &&
      !set.rx.some((r) => r.device_id === d.device_id),
  );
}
function addUE(set: Setup) {
  const board = remaining(set)[0];
  if (!board || set.rx.length >= 2) return;
  const role = set.rx.some((r) => r.role === "A") ? "B" : "A";
  set.rx.push({
    role,
    device_id: board.device_id,
    path: "auto",
    movement: "moving",
    purpose: "target",
  });
}
function add() {
  const set: Setup = {
    tx_device_id: (bases.value.find((d) => d.model === "S31") || bases.value[0])
      .device_id,
    tx_path: "auto",
    rx: [],
  };
  addUE(set);
  addUE(set);
  if (set.rx.length === 2) {
    set.rx[0].movement = "fixed";
    set.rx[0].purpose = "reference";
  }
  sets.value.push(set);
}
// Keep the UE roles independent of board IDs and retain compatible choices.
function assign(set: Setup) {
  const allowed = terminals.value
    .filter((d) => d.device_id !== set.tx_device_id)
    .map((d) => d.device_id);
  const free = allowed.filter((id) => !set.rx.some((r) => r.device_id === id));
  set.rx = set.rx.filter((r) => {
    if (allowed.includes(r.device_id)) return true;
    const next = free.shift();
    if (!next) return false;
    r.device_id = next;
    return true;
  });
  if (!set.rx.length) addUE(set);
}
function swap(set: Setup, index: number, event: Event) {
  const next = (event.target as HTMLSelectElement).value;
  const other = set.rx.find((r) => r.device_id === next);
  if (other) other.device_id = set.rx[index].device_id;
  set.rx[index].device_id = next;
}
// An incompatible direction may have fewer UE slots. Keep the draft when
// switching back so a preview does not erase a previously chosen placement.
const drafts = new Map<Direction, Setup[]>();
function switchDirection(next: Direction) {
  if (next === direction.value) return;
  drafts.set(
    direction.value,
    sets.value.map((s) => ({ ...s, rx: s.rx.map((r) => ({ ...r })) })),
  );
  direction.value = next;
  const previous = drafts.get(next);
  if (previous) {
    sets.value = previous;
    return;
  }
  for (const set of sets.value) {
    if (!bases.value.some((d) => d.device_id === set.tx_device_id)) {
      set.tx_device_id = (
        bases.value.find(
          (d) => !set.rx.some((r) => r.device_id === d.device_id),
        ) || bases.value[0]
      ).device_id;
    }
    assign(set);
  }
}
if (props.job?.scope.device_sets.length) {
  const spec = props.job.scope;
  sites.value = [...spec.tx_site_ids];
  period.value = spec.radio_options[0].period_us / 1000;
  ltf.value = spec.radio_options[0].ltf;
  signals.value = spec.radio_options.map((o) => o.channel + "." + o.mode_id);
  sets.value = spec.device_sets.map((d) => ({
    ...d,
    tx_path: "auto",
    rx: d.rx.map((r) => ({ ...r, path: "auto" })),
  }));
} else add();
function save() {
  action(async () => {
    const options = signals.value.map((v) => {
      const [channel, mode_id] = v.split(".").map(Number);
      return {
        channel,
        mode_id,
        period_us: Math.round(period.value * 1000),
        ltf: ltf.value,
      };
    });
    const selected = new Set(sites.value);
    const job = await api<Job>(
      props.job ? "jobs/" + props.job.job_id : props.root + "jobs",
      {
        name: name.value,
        direction: direction.value,
        tx_site_ids: props.tx
          .map((t) => t.tx_site_id!)
          .filter((id) => selected.has(id)),
        radio_options: options,
        device_sets: sets.value,
      },
      props.job ? "PUT" : "POST",
      props.job?.version,
    );
    await props.saved(job);
  });
}
</script>
<template>
  <form class="stack" @submit.prevent="save">
    <section class="paper stack">
      <h2>测量方向与基站布置</h2>
      <label
        >任务组名称<input
          v-model.trim="name"
          placeholder="例如 教四 115 · 静态测量"
          required
          maxlength="100"
      /></label>
      <div class="direction-options" role="group" aria-label="测量方向">
        <button
          v-for="(name, key) in directionNames"
          type="button"
          :key="key"
          :aria-pressed="direction === key"
          :class="direction === key ? 'primary' : 'outline'"
          @click="switchDirection(key)"
        >
          {{ name }}
        </button>
      </div>
      <small aria-live="polite">
        <template v-if="direction === 'DL'"
          >BS 发射，所有 UE 同时接收。多台 UE 按同包配对。</template
        >
        <template v-else-if="direction === 'UL'"
          >UE 依次发射，BS 接收。每台 UE 回传完成后才轮到下一台。</template
        >
        <template v-else>本站先采下行，再逐台采上行。每组单独归档。</template>
        一个 Job 可选多个 BS，每个 Task 只使用一个 BS 点位。
      </small>
      <TxMap :scene="scene" :tx="tx" v-model="sites" />
      <div class="flow">
        <label v-for="site in tx" :key="site.tx_site_id" class="inline"
          ><input type="checkbox" v-model="sites" :value="site.tx_site_id" />{{
            site.code
          }}
          <small>{{ site.xyz_m.join(" / ") }} m</small></label
        >
      </div>
    </section>
    <section class="paper stack">
      <h2>无线参数</h2>
      <div class="pair">
        <label
          >发包间隔 (ms)<input
            type="number"
            required
            min="0.5"
            max="100"
            step="0.001"
            v-model.number="period"
        /></label>
        <label
          >训练字段<select v-model="ltf">
            <option value="auto">按帧选择 LTF</option>
            <option value="force_lltf">强制 L-LTF</option>
          </select></label
        >
      </div>
      <div class="flow lined" v-for="g in groups" :key="g.c">
        <b>CH {{ g.c }}</b>
        <label v-for="m in g.modes" :key="m.mode_id" class="inline"
          ><input
            type="checkbox"
            v-model="signals"
            :value="g.c + '.' + m.mode_id"
          />{{ m.phy }}</label
        >
      </div>
    </section>
    <section class="paper stack">
      <div class="row">
        <h2>设备组合</h2>
        <span class="grow" /><button type="button" class="outline" @click="add">
          <Plus />添加组合
        </button>
      </div>
      <small
        >S31 仅支持发射。切换方向时会调整不适用的板卡，请核对 BS 和 UE
        的分工。连接时自动识别接法。</small
      >
      <div class="stack lined" v-for="(s, i) in sets" :key="i">
        <div class="flow">
          <b>组合 {{ i + 1 }}</b>
          <label
            >BS 基站设备<select v-model="s.tx_device_id" @change="assign(s)">
              <option
                v-for="d in bases"
                :key="d.device_id"
                :value="d.device_id"
              >
                {{ d.label }}
              </option>
            </select></label
          >
          <span class="grow" /><button
            class="outline"
            v-if="sets.length > 1"
            type="button"
            @click="sets.splice(i, 1)"
          >
            移除组合
          </button>
        </div>
        <div class="flow" v-for="(r, j) in s.rx" :key="r.role">
          <label
            >UE {{ r.role }} 终端设备
            <select :value="r.device_id" @change="(e) => swap(s, j, e)">
              <option
                v-for="d in terminals.filter(
                  (d) => d.device_id !== s.tx_device_id,
                )"
                :key="d.device_id"
                :value="d.device_id"
              >
                {{ d.label }}
              </option>
            </select>
          </label>
          <label
            >布置<select v-model="r.movement">
              <option value="fixed">固定</option>
              <option value="moving">移动</option>
            </select></label
          >
          <label
            >用途<select v-model="r.purpose">
              <option value="target">目标</option>
              <option value="reference">参考</option>
            </select></label
          >
          <button
            v-if="s.rx.length > 1"
            type="button"
            @click="s.rx.splice(j, 1)"
            :aria-label="'移除 UE ' + r.role"
          >
            <Trash2 />
          </button>
        </div>
        <button
          v-if="s.rx.length < 2 && remaining(s).length"
          type="button"
          class="link"
          @click="addUE(s)"
        >
          <Plus />添加 UE
        </button>
        <b>每站 {{ legs(s, direction).length }} 组 · {{ s.rx.length }} 台 UE</b>
        <ConnectionHint :set="s" :direction="direction" />
      </div>
    </section>
    <div class="flow">
      <p>
        {{ sites.length }} 个 BS 点位 × {{ signals.length }} 种信号 ×
        {{ sets.length }} 套设备
      </p>
      <span class="grow" /><button
        class="primary"
        :disabled="busy || !name || !sites.length || !signals.length"
      >
        保存任务组并规划站次
      </button>
    </div>
  </form>
</template>

<style scoped>
.direction-options {
  display: flex;
  flex-wrap: wrap;
  gap: 8px;
}
.direction-options button {
  flex: 1 0 auto;
}
</style>
