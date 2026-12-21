<script setup lang="ts">
import { computed, onMounted, onUnmounted, ref, watch } from "vue";
import {
  ShieldCheck,
  Radio,
  Save,
  SlidersHorizontal,
  AlertTriangle,
} from "lucide-vue-next";
import { api, busy, action } from "./api";
import { paths, reload, type Inventory, type Connections } from "./devices";
import type { Task, Mode, Capabilities } from "./planning";
type Rule = {
  role: string;
  device_id?: string;
  node_id?: string;
  path?: string;
};
type Wiring = {
  wiring_id: string;
  version: number;
  name: string;
  rules: Rule[];
};
type Report = {
  device_check_id: string;
  state: string;
  kind: string;
  invalid_reason?: string;
  fingerprint: string;
  can_trial: boolean;
  trial_target: number;
  matched?: number;
  items: { name: string; state: string; reason: string }[];
  profile?: {
    devices: Connections;
    config: Mode;
    differences: {
      role: string;
      field: string;
      expected: string;
      actual?: string;
    }[];
  };
};
const props = defineProps<{ inventory: Inventory; task?: Task }>();
const emit = defineEmits<{
  preview: [mapping?: Connections];
  connection: [settings: object | null];
}>();
const modes = ref<Mode[]>([]),
  wires = ref<Wiring[]>([]),
  selected = ref(""),
  editing = ref(false);
const name = ref(""),
  rules = ref<Rule[]>([]);
const tx = ref(
  props.inventory.devices.find((b) => b.firmware_id === 2)?.device_id ?? "",
);
const available = computed(() =>
  props.inventory.devices.filter(
    (b) => b.device_id !== tx.value && b.firmware_id !== 2,
  ),
);
const rx = ref(available.value.map((b) => b.device_id));
watch(tx, () => {
  rx.value = available.value.map((b) => b.device_id);
});
const radio = ref("11-4"),
  period = ref(10),
  target = ref(100),
  ltf = ref("auto");
const mode = computed(() =>
  modes.value.find((m) => m.channel + "-" + m.mode_id === radio.value),
);
const roles = computed(() =>
  props.task
    ? [
        { role: "tx", device_id: props.task.radio.tx_device_id },
        ...props.task.radio.rx.map(({ role, device_id }) => ({
          role,
          device_id,
        })),
      ]
    : [
        { role: "tx", device_id: tx.value },
        ...available.value
          .filter((b) => rx.value.includes(b.device_id))
          .map((b, i) => ({ role: ["A", "B"][i], device_id: b.device_id })),
      ],
);
const config = computed(() => ({
  ...(props.task
    ? { task_id: props.task.task_id, task_version: props.task.version }
    : {
        devices: { tx_device_id: tx.value, rx: roles.value.slice(1) },
        option: {
          channel: mode.value?.channel,
          mode_id: mode.value?.mode_id,
          period_us: Math.round(period.value * 1000),
          ltf: ltf.value,
        },
        target_count: target.value,
      }),
  wiring_id: selected.value || null,
}));
const report = ref<Report>(),
  ack = ref(false),
  confirming = ref(false),
  notice = ref(""),
  loading = ref(false);
const wired = computed(() =>
  wires.value.find((w) => w.wiring_id === selected.value),
);
const running = computed(() =>
  ["preparing", "sending", "draining", "stopping", "recovering"].includes(
    report.value?.state || "",
  ),
);
const differences = computed(() => report.value?.profile?.differences || []);
const needAck = computed(() => differences.value.length > 0 && !ack.value);
const state: Record<string, string> = {
  checked: "只读检查 · 未试发",
  passed: "试发通过",
  blocked: "存在阻断项",
  preparing: "准备中",
  sending: "试发中",
  draining: "回读中",
  stopping: "正在释放",
  recovering: "正在恢复",
  expired: "结果已失效",
  failed: "试发未通过",
};
const tags: Record<string, string> = {
  warning: "注意",
  unknown: "未知",
  skipped: "未执行",
  pass: "通过",
  fail: "失败",
  running: "进行中",
};
const label = (id: string) => {
  const b = props.inventory.devices.find((b) => b.device_id === id);
  return b?.alias || b?.label || "未知设备";
};
function show(k: string, v?: string) {
  if (!v) return "无";
  if (k === "device_id") return label(v);
  if (k === "path") return paths[v] || v;
  return (
    props.inventory.nodes.find((n) => n.node_id === v)?.name || "未登记节点"
  );
}
let ticket = 0,
  watchdog = 0,
  polling = false;
function clear() {
  ticket++;
  report.value = undefined;
  confirming.value = false;
  ack.value = false;
  notice.value = "";
  emit("preview", undefined);
}
watch(() => JSON.stringify(config.value), clear);
watch(
  () => [
    report.value?.state,
    report.value?.fingerprint,
    ack.value,
    selected.value,
  ],
  () => {
    const r = report.value;
    const ready =
      r && ["checked", "passed"].includes(r.state) && !needAck.value;
    emit(
      "connection",
      selected.value
        ? ready
          ? { wiring_id: selected.value, confirmed_path: r.fingerprint }
          : null
        : {},
    );
    emit(
      "preview",
      r && !["expired", "failed", "blocked", "recovering"].includes(r.state)
        ? r.profile?.devices
        : undefined,
    );
    if (!r?.can_trial) confirming.value = false;
  },
  { immediate: true },
);
async function poll() {
  if (polling || loading.value) return;
  const r = report.value;
  const id =
    r?.device_check_id ||
    (!props.task && props.inventory.trial?.device_check_id);
  if (!id || (r && ["expired", "failed", "blocked"].includes(r.state))) return;
  polling = true;
  const t = ticket;
  try {
    const fresh = await api<Report>("checks/" + id);
    if (t === ticket) {
      if (fresh.state !== r?.state) await reload();
      if (t !== ticket) return;
      report.value = fresh;
      notice.value = "";
    }
  } catch (e) {
    if (t === ticket) {
      clear();
      notice.value = "检查状态未更新，请重新核对。" + (e as Error).message;
    }
  } finally {
    polling = false;
  }
}
function check(trial = false) {
  const previous = report.value;
  if (trial && (!previous?.can_trial || !confirming.value || needAck.value))
    return;
  const args = {
    ...config.value,
    kind: trial ? "trial" : "inspect",
    ...(trial
      ? {
          confirm_trial: previous?.fingerprint,
          ...(ack.value ? { confirmed_path: previous?.fingerprint } : {}),
        }
      : {}),
  };
  clear();
  const t = ticket;
  loading.value = true;
  api<Report>("checks", args)
    .then((r) => {
      if (t === ticket) {
        report.value = r;
        ack.value = trial && !!r.profile?.differences.length;
      }
    })
    .catch((e) => {
      if (t === ticket) notice.value = e.message;
    })
    .finally(() => {
      loading.value = false;
    });
}
function edit() {
  const preset = wired.value;
  name.value = preset?.name || "";
  // Empty fields in an existing preset are wildcards, even when an actual
  // board fills the role today. Keep rules for currently absent roles too.
  if (preset) {
    const saved = new Map(preset.rules.map((rule) => [rule.role, rule]));
    const all = new Set([...roles.value.map((r) => r.role), ...saved.keys()]);
    rules.value = [...all].map((role) => ({
      role,
      device_id: "",
      ...saved.get(role),
    }));
  } else rules.value = roles.value.map((item) => ({ ...item }));
  editing.value = true;
}
function save(asNew: boolean) {
  action(async () => {
    const existing = asNew ? undefined : wired.value;
    const clean = rules.value
      .map((r) => Object.fromEntries(Object.entries(r).filter(([, v]) => !!v)))
      .filter((r) => Object.keys(r).length > 1);
    const saved = await api<Wiring>(
      existing ? "wiring/" + existing.wiring_id : "wiring",
      { name: name.value, rules: clean },
      existing ? "PUT" : "POST",
      existing?.version,
    );
    wires.value = [
      saved,
      ...wires.value.filter((w) => w.wiring_id !== saved.wiring_id),
    ];
    selected.value = saved.wiring_id;
    editing.value = false;
    clear();
  });
}
onMounted(async () => {
  watchdog = window.setInterval(poll, 1600);
  try {
    wires.value = (await api<{ items: Wiring[] }>("wiring")).items;
    if (!props.task)
      modes.value = (await api<Capabilities>("capabilities")).modes;
    await poll();
  } catch (e) {
    notice.value = (e as Error).message;
  }
});
onUnmounted(() => {
  ticket++;
  clearInterval(watchdog);
});
</script>
<template>
  <div class="checker" :class="{ compact: task }">
    <div class="rowTitle">
      <strong><ShieldCheck />接法与自检</strong
      ><small>{{
        inventory.binding ? "设备占用中" : inventory.trial ? "正在恢复" : "空闲"
      }}</small>
    </div>
    <fieldset :disabled="running || loading">
      <div class="line">
        <label class="grow"
          >期望接法<select
            v-model="selected"
            aria-label="期望接法"
            @change="editing = false"
          >
            <option value="">自动选路 · 无预设</option>
            <option v-for="w in wires" :value="w.wiring_id" :key="w.wiring_id">
              {{ w.name }}
            </option>
          </select></label
        >
        <button v-if="!task" class="outline" @click="edit" :disabled="editing">
          <SlidersHorizontal />{{ wired ? "编辑" : "建预设" }}
        </button>
      </div>
      <div v-if="editing" class="edit">
        <label
          >预设名称<input
            maxlength="60"
            v-model="name"
            placeholder="例如 PC-A 与 MiniHost 分布式"
        /></label>
        <div v-for="r in rules" :key="r.role" class="wireRule">
          <b>{{ r.role }}</b>
          <select :aria-label="r.role + ' 预期板卡'" v-model="r.device_id">
            <option value="">任意板卡</option>
            <option
              v-for="b in inventory.devices"
              :value="b.device_id"
              :key="b.device_id"
            >
              {{ label(b.device_id) }}
            </option>
          </select>
          <select
            :aria-label="r.role + ' 预期节点'"
            :value="r.node_id || ''"
            @change="r.node_id = ($event.target as HTMLSelectElement).value"
          >
            <option value="">任意节点</option>
            <option
              v-for="n in inventory.nodes.filter((x) => !x.revoked_at)"
              :value="n.node_id"
              :key="n.node_id"
            >
              {{ n.name }}
            </option>
          </select>
          <select
            :aria-label="r.role + ' 预期接口'"
            :value="r.path || ''"
            @change="r.path = ($event.target as HTMLSelectElement).value"
          >
            <option value="">任意接口</option>
            <option
              v-for="p in r.role === 'tx'
                ? ['usb', 'ethernet', 'air']
                : ['usb', 'cache']"
              :value="p"
              :key="p"
            >
              {{ paths[p] }}
            </option>
          </select>
        </div>
        <div class="line">
          <button
            class="primary"
            :disabled="busy || !name.trim()"
            @click="save(false)"
          >
            <Save />保存预设
          </button>
          <button
            v-if="wired"
            class="outline"
            :disabled="busy || !name.trim()"
            @click="save(true)"
          >
            另存
          </button>
          <button @click="editing = false">取消</button>
        </div>
      </div>
      <details v-if="!task" class="configure">
        <summary>
          {{ label(tx) }} →
          {{
            roles
              .slice(1)
              .map((r) => label(r.device_id))
              .join("、") || "请选择接收板"
          }}
          · CH {{ mode?.channel }} · {{ mode?.phy }} · {{ period }} ms
        </summary>
        <div class="settings">
          <label
            >发射板<select v-model="tx" aria-label="自检发射板">
              <option
                v-for="b in inventory.devices"
                :key="b.device_id"
                :value="b.device_id"
              >
                {{ label(b.device_id) }}
              </option>
            </select></label
          >
          <div>
            接收板<label class="tick" v-for="b in available" :key="b.device_id"
              ><input type="checkbox" v-model="rx" :value="b.device_id" />{{
                label(b.device_id)
              }}</label
            >
          </div>
          <label
            >信道与制式<select v-model="radio">
              <option
                v-for="m in modes"
                :key="m.channel + '-' + m.mode_id"
                :value="m.channel + '-' + m.mode_id"
              >
                CH {{ m.channel }} · {{ m.phy }}
              </option>
            </select></label
          >
          <label
            >训练序列<select v-model="ltf">
              <option value="auto">自动</option>
              <option value="force_lltf">强制 LLTF</option>
            </select></label
          >
          <label
            >间隔 (ms)<input
              type="number"
              min="0.5"
              max="100"
              step="0.5"
              v-model.number="period"
          /></label>
          <label
            >计划包数<input
              type="number"
              min="1"
              max="5000"
              v-model.number="target"
          /></label>
        </div>
      </details>
    </fieldset>
    <div class="actions">
      <button
        class="primary"
        :disabled="
          loading ||
          running ||
          editing ||
          (!task && (!mode || !rx.length || !target || !period))
        "
        @click="check()"
      >
        <ShieldCheck />{{ loading ? "正在检查…" : "只读检查" }}
      </button>
      <button
        class="outline"
        :disabled="
          !report?.can_trial ||
          !!inventory.binding ||
          editing ||
          needAck ||
          loading ||
          confirming
        "
        @click="confirming = true"
      >
        <Radio />试发自检
      </button>
    </div>
    <small v-if="!report && !notice"
      >只读检查不改变设备状态。试发前需另行确认。</small
    >
    <div v-if="notice" class="error" role="alert">{{ notice }}</div>
    <div v-if="report" aria-live="polite" class="report" :class="report.state">
      <strong>{{ state[report.state] }}</strong>
      <div v-if="report.invalid_reason">{{ report.invalid_reason }}</div>
      <template v-if="report.state !== 'expired'">
        <div v-for="item in report.items" :key="item.name" class="result">
          <span :class="item.state">{{ tags[item.state] }}</span>
          <div>{{ item.name }} · {{ item.reason }}</div>
        </div>
        <div v-if="differences.length" class="impact">
          <p v-for="d in differences" :key="d.role + d.field">
            {{ d.role }} · 期望 {{ show(d.field, d.expected) }}，实际
            {{ show(d.field, d.actual) }}
          </p>
          <small>设备按实际接法占用，缓存接收在录制结束后回传。</small>
          <label class="tick" v-if="report.kind === 'inspect'"
            ><input type="checkbox" v-model="ack" />按当前接法继续</label
          >
        </div>
      </template>
    </div>
    <div v-if="confirming && report?.profile" class="impact" role="alert">
      <strong><AlertTriangle />确认试发范围</strong>
      <p>
        CH {{ report.profile.config.channel }} ·
        {{ report.profile.config.phy }} · 目标
        {{ report.trial_target }} 个有效事件
      </p>
      <p v-for="(b, r) in report.profile.devices" :key="r">
        {{ r }} · {{ label(b.device_id) }} · {{ b.port }}
      </p>
      <p>
        将独占设备并发射测试信号，可能清空临时缓存。请确认无在途数据。试发不写入采集档案。
      </p>
      <div class="line">
        <button
          class="primary"
          :disabled="loading || needAck || !!inventory.binding"
          @click="check(true)"
        >
          确认试发</button
        ><button class="outline" @click="confirming = false">取消</button>
      </div>
    </div>
  </div>
</template>
<style scoped>
.checker {
  display: grid;
  gap: 14px;
  min-width: 0;
  border-radius: 14px;
  border: 1px solid var(--line);
  padding: 18px 20px;
  background: var(--panel);
  font-size: 14px;
  overflow-wrap: anywhere;
}
.compact {
  padding: 10px 0 0;
  border: none;
}
.rowTitle,
.line,
.actions,
strong,
.tick {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.rowTitle {
  justify-content: space-between;
}
.rowTitle strong {
  font-size: 17px;
}
.rowTitle svg {
  width: 20px;
  color: var(--accent);
}
fieldset {
  padding: 0;
  border: 0;
  margin: 0;
  min-width: 0;
  display: grid;
  gap: 12px;
}
label,
small,
.settings {
  color: var(--secondary);
  font-size: 13px;
}
.line {
  align-items: flex-end;
}
.grow,
.actions button {
  flex: 1 1 auto;
}
.grow {
  min-width: 120px;
  max-width: 100%;
  flex-basis: 130px;
}
input:not([type="checkbox"]),
select {
  margin-top: 5px;
  font-size: 14px;
  min-height: 40px;
  color: var(--ink);
}
.tick {
  flex-wrap: nowrap;
  margin: 6px 0;
  color: var(--ink);
}
.tick input {
  flex: none;
}
summary {
  cursor: pointer;
  color: var(--accent);
  font-weight: 600;
  line-height: 1.6;
}
.settings {
  display: grid;
  grid-template-columns: repeat(2, minmax(0, 1fr));
  gap: 10px;
  margin-top: 12px;
}
.edit,
.report,
.impact,
.error {
  background: var(--soft);
  border-radius: 10px;
  padding: 12px;
  display: grid;
  gap: 8px;
  font-size: 13px;
}
.wireRule {
  display: grid;
  grid-template-columns: 24px 1fr 1fr;
  align-items: center;
  gap: 5px;
}
.wireRule select:nth-child(2) {
  grid-column: span 2;
}
.wireRule select:nth-child(3) {
  grid-column: 2;
}
.wireRule select {
  margin: 0;
}
.result {
  display: grid;
  grid-template-columns: 48px minmax(0, 1fr);
  gap: 5px;
  color: var(--secondary);
  line-height: 1.55;
}
.pass,
.passed > strong {
  color: var(--success);
}
.unknown,
.warning,
.expired,
.recovering,
.impact {
  color: var(--warm);
}
.fail,
.blocked > strong,
.failed > strong,
.error {
  color: var(--bad);
}
.error {
  background: var(--bad-bg);
}
.impact {
  background: var(--warn-bg);
}
.impact p {
  margin: 0;
}
@media (max-width: 650px) {
  button,
  select,
  summary,
  .tick {
    min-height: 44px;
  }
  .checker:not(.compact) {
    padding: 15px;
  }
}
</style>
