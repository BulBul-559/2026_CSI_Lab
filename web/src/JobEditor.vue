<script setup lang="ts">
import { ref, computed } from "vue";
import { Plus, Trash2 } from "lucide-vue-next";
import { api, action, busy, type Site, type Scene } from "./api";
import type { Job, Setup, Mode, Device } from "./planning";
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
function reset(set: Setup) {
  set.tx_path = "auto";
  set.rx = props.devices
    .filter((d) => d.model === "C5" && d.device_id !== set.tx_device_id)
    .map((d) => ({
      role: d.firmware_id === 0 ? "A" : "B",
      device_id: d.device_id,
      path: "auto",
      movement: "moving",
      purpose: "target",
    }));
  if (set.rx.length === 2) {
    set.rx[0].movement = "fixed";
    set.rx[0].purpose = "reference";
  }
}
function add() {
  const set: Setup = {
    tx_device_id: props.devices.find((d) => d.model === "S31")!.device_id,
    tx_path: "auto",
    rx: [],
  };
  reset(set);
  sets.value.push(set);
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
      <h2>发射位置</h2>
      <label
        >任务组名称<input
          v-model.trim="name"
          placeholder="例如 教四 115 · 静态测量"
          required
          maxlength="100"
      /></label>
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
      <small>只需指定设备和分工。连接时自动识别控制与回传方式。</small>
      <div class="stack lined" v-for="(s, i) in sets" :key="i">
        <div class="flow">
          <b>组合 {{ i + 1 }}</b>
          <label
            >发射设备<select v-model="s.tx_device_id" @change="reset(s)">
              <option
                v-for="d in devices"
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
          <b>C5 {{ r.role }}</b>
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
            :aria-label="'移除接收机 ' + r.role"
          >
            <Trash2 />
          </button>
        </div>
        <button
          v-if="
            s.rx.length === 1 &&
            devices.find((d) => d.device_id === s.tx_device_id)?.model === 'S31'
          "
          type="button"
          class="link"
          @click="reset(s)"
        >
          恢复默认双接收布置
        </button>
        <ConnectionHint :set="s" />
      </div>
    </section>
    <div class="flow">
      <p>
        {{ sites.length }} 个位置 × {{ signals.length }} 种信号 ×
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
