<script setup lang="ts">
import { ref, computed, onMounted } from "vue";
import { Download } from "lucide-vue-next";
import { api, action, busy, error, allPages } from "./api";
import type { Task, Plan, Stop, Device } from "./planning";
const props = defineProps<{
  task: Task;
  devices: Device[];
  refresh: () => Promise<void>;
}>();
const root = "tasks/" + props.task.task_id + "/";
const plans = ref<Plan[]>([]),
  plan = ref<Plan>(),
  visits = ref<Stop[]>([]),
  more = ref(false),
  offset = ref(0);
const active = computed(
  () =>
    !!plan.value &&
    plan.value.plan_version_id === props.task.active_plan_version_id,
);
const reason = ref(""),
  target = ref<Stop>(),
  change = ref(""),
  reverse = ref(false);
const count = ref<{
  required: number;
  skipped: number;
  unvisited: number;
  completed: number;
  retry: number;
  pending_review: number;
}>();
const label = (id: string) =>
  props.devices.find((d) => d.device_id === id)?.label;
const route = (p: Plan) => "plans/" + p.plan_version_id + "/stations";
async function load(p: Plan, cursor = 0) {
  const page = await api(route(p) + "?limit=30&cursor=" + cursor);
  visits.value = page.items;
  more.value = page.has_more;
  offset.value = cursor;
  plan.value = p;
  target.value = undefined;
  reason.value = "";
  reverse.value = false;
  if (active.value)
    count.value = await api("coverage?task_id=" + props.task.task_id);
}
async function init() {
  plans.value = (await api(root + "plans")).items;
  await load(plans.value[0]);
}
onMounted(() => init().catch((e) => (error.value = e.message)));
function publish() {
  action(async () => {
    const { plan_version_id, base_plan_version_id, preview_hash } = plan.value!;
    await api(
      root + "publish-plan",
      { plan_version_id, base_plan_version_id, preview_hash },
      "POST",
      props.task.version,
    );
    await props.refresh();
  });
}
function mark() {
  action(async () => {
    const s = target.value!;
    await api(
      "stations/" + s.station_id + (s.skip_reason ? "/resume" : "/skip"),
      { reason: reason.value, plan_version_id: plan.value!.plan_version_id },
      "POST",
      s.version,
    );
    await load(plan.value!, offset.value);
  });
}
function revise() {
  action(async () => {
    const old = await allPages<Stop>(route(plan.value!));
    const stations = old.reverse().map((v) => ({
      station_id: v.station_id,
      instruction: v.instruction,
      required: v.required,
      rx: v.rx.map(({ role, location_id, orientation, note }) => ({
        role,
        location_id,
        orientation,
        note,
      })),
    }));
    await api(
      root + "plans",
      {
        base_plan_version_id: plan.value!.plan_version_id,
        reason: change.value,
        stations,
        plan_input: { order: "reverse" },
      },
      "POST",
      props.task.version,
    );
    await props.refresh();
  });
}
</script>
<template>
  <section class="paper stack" v-if="plan">
    <div class="flow">
      <h2>站次清单</h2>
      <span class="grow" />
      <select
        aria-label="计划版本"
        class="compact"
        :value="plan.plan_version_id"
        :disabled="busy"
        @change="
          (e) =>
            action(() =>
              load(plans[(e.target as HTMLSelectElement).selectedIndex]),
            )
        "
      >
        <option
          v-for="p in plans"
          :key="p.plan_version_id"
          :value="p.plan_version_id"
        >
          V{{ p.revision_no }} ·
          {{
            p.state === "draft"
              ? "草稿"
              : p.plan_version_id === task.active_plan_version_id
                ? "执行中版本"
                : "历史"
          }}
        </option>
      </select>
      <a :href="'/api/v1/' + route(plan) + '.csv'" download
        ><Download /> 导出 CSV</a
      >
    </div>
    <p>
      发射 {{ label(task.radio.tx_device_id) }} · {{ task.radio.tx_path }} ·
      {{ task.radio.period_us / 1000 }} ms · {{ task.radio.ltf }} · 目标
      {{ task.capture.target_count }} 包 · 等待
      {{ task.capture.settle_ms / 1000 }} s
    </p>
    <div class="flow">
      <small v-for="r in task.radio.rx" :key="r.role"
        >{{ r.role }} · {{ label(r.device_id) }} · {{ r.path }} ·
        {{ r.movement === "fixed" ? "固定" : "移动" }} ·
        {{ r.purpose === "target" ? "目标" : "参考" }}</small
      >
    </div>
    <p v-if="plan.reason !== 'initial'">{{ plan.reason }}</p>
    <div class="flow" v-if="active && count">
      <strong class="stamp">已发布</strong> 完成 {{ count.completed }} /
      {{ count.required }} 站 · 未到访 {{ count.unvisited }} · 跳过
      {{ count.skipped }} · 待审 {{ count.pending_review }} · 待复采
      {{ count.retry }} <span class="grow" /><button
        class="outline"
        @click="reverse = !reverse"
      >
        反转站次顺序
      </button>
    </div>
    <template v-if="plan.state === 'draft'">
      <button
        v-if="plan.base_plan_version_id === task.active_plan_version_id"
        class="primary"
        :disabled="busy"
        @click="publish"
      >
        发布此计划
      </button>
      <p v-else>此草稿的基础版本已过期。</p>
    </template>
    <form v-if="reverse" class="flow" @submit.prevent="revise">
      <label>变更原因<input v-model.trim="change" required /></label
      ><button class="outline" :disabled="busy || !change">创建逆序草稿</button>
    </form>
    <div class="flow lined" v-for="v in visits" :key="v.station_id">
      <b>#{{ v.ordinal }}</b>
      <div v-for="p in v.rx" :key="p.role">
        <b>{{ p.role }} · {{ p.code }}</b
        ><br /><small>{{ p.xyz_m.join(" / ") }} m</small>
      </div>
      <p>{{ v.instruction }} {{ v.skip_reason }}</p>
      <span class="grow" />
      <a
        v-if="active && !v.skip_reason"
        class="launch"
        :href="'#station/' + v.station_id"
        >进入采集</a
      >
      <button
        v-if="active"
        class="link"
        :disabled="busy"
        @click="
          target = v;
          reason = '';
        "
      >
        {{ v.skip_reason ? "恢复" : "跳过" }}
      </button>
      <form v-if="target === v" class="flow" @submit.prevent="mark">
        <input
          class="compact"
          v-model.trim="reason"
          placeholder="填写原因"
          required
        /><button type="button" @click="target = undefined">取消</button
        ><button class="primary" :disabled="busy || !reason">确认</button>
      </form>
    </div>
    <div class="flow" v-if="offset || more">
      <button
        :disabled="busy || !offset"
        @click="action(() => load(plan!, offset - 30))"
      >
        上一页</button
      >{{ offset / 30 + 1
      }}<button
        :disabled="busy || !more"
        @click="action(() => load(plan!, offset + 30))"
      >
        下一页
      </button>
    </div>
  </section>
</template>
