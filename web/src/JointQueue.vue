<script setup lang="ts">
import { ref, computed, watch, onMounted } from "vue";
import { ListChecks, Route, ChevronRight, Plus } from "lucide-vue-next";
import { api, busy, action, error, type Site } from "./api";
import {
  titles,
  radio,
  label,
  legLabel,
  sceneRole,
  type Preview,
  type Summary,
} from "./joint";
import { legs, directionName, type Task } from "./planning";
import VisitConsole from "./VisitConsole.vue";
const props = defineProps<{ tasks: Task[]; sites: Site[]; jobId: string }>();
const root = "jobs/" + props.jobId + "/queues";
const tasks = props.tasks.filter((t) => t.active_plan_version_id);
const saved = ref<Summary[]>([]),
  active = ref(""),
  preview = ref<Preview>(),
  page = ref(0);
const selected = ref(tasks.map((t) => t.task_id)),
  order = ref("rx"),
  review = ref("each"),
  gaps = ref(true),
  group = ref(false),
  same = ref(false);
const presets = ref<{ wiring_id: string; name: string }[]>([]),
  wiring = ref("");
const orders = [
  ["rx", "UE 位置优先"],
  ["tx", "BS 位置优先"],
  ["task", "按 Task"],
  ["shortest", "估算最短移动"],
  ["custom", "自定义顺序"],
];
const scope = computed(() => ({
  task_ids: selected.value.slice(),
  order: order.value,
  review: review.value,
  gaps_only: gaps.value,
  group_channel: group.value,
  setup_note: same.value
    ? "已确认所选配置使用相同实体板卡、天线安装和朝向"
    : null,
  wiring_id: wiring.value || null,
}));
watch(scope, () => {
  preview.value = undefined;
  page.value = 0;
});
const warnings = computed(() =>
  Array.from(new Set(Object.values(preview.value?.issues || {}).flat())),
);
const showing = computed(
  () =>
    preview.value?.visits.slice(page.value * 16, page.value * 16 + 16) || [],
);
const skips = computed(() =>
  Object.entries(preview.value?.excluded || {})
    .map(([k, n]) => titles[k] + " " + n)
    .join(" · "),
);
async function load() {
  const [list, w] = await Promise.all([api(root), api("wiring")]);
  saved.value = list.items;
  presets.value = w.items;
}
onMounted(() => load().catch((e) => (error.value = e.message)));
function plan() {
  action(async () => {
    const payload = scope.value;
    const result = await api<Preview>(root + "/preview", payload);
    if (payload === scope.value) {
      preview.value = result;
      page.value = 0;
    }
  });
}
function save() {
  action(async () => {
    if (!preview.value) return;
    const result = await api(root, {
      scope: scope.value,
      preview_hash: preview.value.preview_hash,
    });
    active.value = result.queue_id;
    preview.value = undefined;
  });
}
function back() {
  active.value = "";
  action(load);
}
</script>

<template>
  <VisitConsole v-if="active" :key="active" :queue-id="active" @exit="back" />
  <div v-else class="joint-layout">
    <aside class="paper stack">
      <div class="row">
        <ListChecks />
        <h2>选择已发布的任务</h2>
        <span class="grow" /><button
          class="link"
          @click="
            selected =
              selected.length === tasks.length
                ? []
                : tasks.map((t) => t.task_id)
          "
        >
          {{ selected.length === tasks.length ? "清空" : "全选" }}
        </button>
      </div>
      <div class="joint-tasks">
        <label
          v-for="t in tasks"
          :key="t.task_id"
          class="row"
          :class="{ picked: selected.includes(t.task_id) }"
          ><input type="checkbox" v-model="selected" :value="t.task_id" /><span
            >BS {{ sites.find((p) => p.tx_site_id === t.tx_site_id)?.code }} ·
            {{ radio(t) }} · {{ directionName(t.radio.direction) }}<br /><small
              >{{
                t.name || "组合 " + (Number(t.combination.split(".")[2]) + 1)
              }}
              · 每站 {{ legs(t.radio, t.radio.direction).length }} 组 ×
              {{ t.capture.target_count }}
              {{
                t.radio.rx.length === 1 || t.radio.direction === "UL"
                  ? "包"
                  : "对"
              }}</small
            ></span
          ></label
        >
      </div>
      <label
        >到访顺序<select v-model="order">
          <option v-for="o in orders" :key="o[0]" :value="o[0]">
            {{ o[1] }}
          </option>
        </select></label
      >
      <label
        >人工审核<select v-model="review">
          <option value="each">逐组审核</option>
          <option value="visit">本站集中复核</option>
        </select></label
      >
      <label v-if="presets?.length"
        >接法预设<select v-model="wiring">
          <option value="">按当前设备</option>
          <option v-for="w in presets" :value="w.wiring_id" :key="w.wiring_id">
            {{ w.name }}
          </option>
        </select></label
      >
      <label class="row"
        ><input type="checkbox" v-model="gaps" />仅缺失及待复采</label
      >
      <label class="row"
        ><input type="checkbox" v-model="group" />站内优先同信道</label
      >
      <label class="row"
        ><input
          type="checkbox"
          v-model="same"
        />已核对相同板卡、安装和朝向</label
      >
      <small
        >布置信息缺失时，只有确认相同后才合并同点位。已知差异始终分开。</small
      >
      <button
        class="primary"
        :disabled="busy || !selected.length"
        @click="plan"
      >
        <Route />预览队列 · {{ selected.length }} 项
      </button>
    </aside>
    <div class="stack">
      <section class="paper stack">
        <div class="flow">
          <Route />
          <h2>联合队列</h2>
          <span class="grow" /><small>预览不占用设备</small>
        </div>
        <template v-if="preview">
          <div class="counts">
            <div>
              <strong>{{ preview.visits.length }}</strong><small>次到访</small>
            </div>
            <div>
              <strong>{{ preview.groups }}</strong><small>组录制</small>
            </div>
            <div>
              <strong>{{ preview.switches }}</strong><small>次配置切换</small>
            </div>
            <div>
              <strong>{{ preview.distance_m.toFixed(2) }}</strong><small
                >米 · 直线估算</small
              >
            </div>
          </div>
          <small v-if="skips">已排除　{{ skips }}</small>
          <p v-if="warnings.length" class="issue">
            设备检查　{{ warnings.join(" · ") }}。可先保存，执行前重新核验。
          </p>
          <p v-if="!preview.groups">没有符合条件的站次。</p>
          <template v-else>
            <div class="flow">
              <small
                >{{
                  review === "each"
                    ? "每组完成后等待审核"
                    : "本站全部录完后集中复核"
                }}
                · 保存后可拖动重排</small
              >
              <span class="grow" /><button
                class="primary"
                :disabled="busy"
                @click="save"
              >
                <Plus />保存并查看队列
              </button>
            </div>
            <details v-for="v in showing" :key="v.ordinal" class="lined">
              <summary>
                第 {{ v.ordinal }} 次　{{ label(v) }}　<small
                  >{{ v.lines.length }} 组 ·
                  {{
                    v.move.length
                      ? "移动 " + v.move.map(sceneRole).join("、")
                      : "原位"
                  }}{{ v.setup.unknown ? " · 需核对布置" : "" }}</small
                >
              </summary>
              <div
                v-for="l in v.lines"
                :key="l.station_id + l.leg"
                class="detail"
              >
                {{ legLabel(l.leg) }} · {{ radio(preview.plans[l.task_id]) }} ·
                原站号
                {{ l.station_no }}
                <small class="issue">{{
                  preview.issues[l.task_id]?.join(" · ")
                }}</small>
              </div>
            </details>
            <div v-if="preview.visits.length > 16" class="flow">
              <button class="outline" :disabled="!page" @click="page--">
                上一页</button
              >{{ page + 1 }} / {{ Math.ceil(preview.visits.length / 16) }}
              <button
                class="outline"
                :disabled="(page + 1) * 16 >= preview.visits.length"
                @click="page++"
              >
                下一页
              </button>
            </div>
          </template>
        </template>
        <p v-else>
          选择同一 Job 的一个或多个 Task，预览每次需要摆放的设备和录制的配置。
        </p>
      </section>
      <section class="paper stack" v-if="saved.length">
        <h2>已保存的队列</h2>
        <button
          v-for="s in saved"
          :key="s.queue_id"
          class="row saved"
          @click="active = s.queue_id"
        >
          <span
            >{{ s.visits }} 次到访 · {{ s.accepted }} /
            {{ s.groups }} 组通过<br /><small
              >{{ new Date(s.updated_at).toLocaleString() }} ·
              {{ s.review === "each" ? "逐组审核" : "本站集中复核" }}</small
            ></span
          >
          <span class="grow" />{{ titles[s.state] }}<ChevronRight />
        </button>
      </section>
    </div>
  </div>
</template>
<style scoped>
.joint-layout {
  display: grid;
  grid-template-columns: minmax(260px, 315px) minmax(0, 1fr);
  gap: 20px;
  align-items: start;
}
.joint-tasks {
  max-height: 330px;
  overflow: auto;
  display: grid;
  gap: 4px;
}
.joint-tasks label,
.counts > div,
.saved {
  padding: 10px 12px;
  border-radius: 8px;
  cursor: pointer;
}
.picked,
.saved:hover {
  background: var(--shade);
  color: var(--action);
}
.counts {
  display: grid;
  grid-template-columns: repeat(4, minmax(0, 1fr));
  gap: 10px;
}
.counts > div {
  background: var(--soft);
  display: grid;
  gap: 4px;
  cursor: default;
}
.counts strong {
  font-size: 23px;
  font-variant-numeric: tabular-nums;
  color: var(--action);
}
.saved {
  width: 100%;
  text-align: left;
  height: auto;
  white-space: normal;
}
summary {
  font-size: 14px;
  font-weight: 600;
  cursor: pointer;
}
.detail {
  font-size: 13px;
  margin: 10px 0 0 16px;
}
@media (max-width: 820px) {
  .joint-layout {
    grid-template-columns: minmax(0, 1fr);
  }
  .counts {
    grid-template-columns: 1fr 1fr;
  }
}
</style>
