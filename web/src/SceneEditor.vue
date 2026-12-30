<script setup lang="ts">
import { ref } from "vue";
import { X, Box } from "lucide-vue-next";
import { api, busy, action, iqSupported } from "./api";
const props = defineProps<{
  initializing?: boolean;
  save: (data: any) => Promise<void>;
}>();
defineEmits(["close"]);
const description = ref("");
const empty = ref(false);
const job = ref("Job 01");
const kind = ref("csi");
const unit = ref("m"),
  up = ref("Y"),
  origin = ref("房间坐标原点"),
  ground = ref(0);
const offset = ref([0, 0, 0]);
const yaw = ref(0),
  mirror = ref(false);
const file = ref<File>();
function change(e: Event) {
  file.value = (e.target as HTMLInputElement).files?.[0];
  up.value =
    file.value?.name.toLowerCase().endsWith(".glb") &&
    !file.value?.name.toLowerCase().endsWith("_zup.glb")
      ? "Y"
      : "Z";
  unit.value = file.value?.name.toLowerCase().endsWith(".stl") ? "" : "m";
}
function submit() {
  action(async () => {
    if (!iqSupported.value && kind.value !== "csi")
      throw Error("当前 Hub 未确认支持 IQ，请刷新页面重新检查。");
    let model_asset_id = null,
      registration = null;
    if (!empty.value && file.value) {
      const form = new FormData();
      form.append("file", file.value);
      model_asset_id = (await api("assets", form)).asset_id;
      const s = unit.value === "mm" ? 0.001 : unit.value === "cm" ? 0.01 : 1;
      const t = (yaw.value * Math.PI) / 180,
        a = Math.cos(t) * s,
        b = Math.sin(t) * s,
        m = mirror.value ? -1 : 1;
      const [x, y, z] = offset.value;
      const matrix =
        up.value === "Y"
          ? [
              [m * a, 0, b, x],
              [m * b, 0, -a, y],
              [0, s, 0, z],
              [0, 0, 0, 1],
            ]
          : [
              [m * a, -b, 0, x],
              [m * b, a, 0, y],
              [0, 0, s, z],
              [0, 0, 0, 1],
            ];
      registration = {
        source_unit: unit.value,
        up_axis: up.value,
        model_to_project: matrix,
      };
    }
    await props.save({
      description: description.value,
      first_job: job.value,
      ...(kind.value === "csi"
        ? {}
        : { first_job_kind: "iq", first_job_source: kind.value }),
      model_asset_id,
      registration,
      frame: {
        origin: origin.value,
        axis_directions: ["north", "east", "up"],
        handedness: "left",
        ground_z_m: ground.value,
        reference: "天线中心",
      },
    });
  });
}
</script>
<template>
  <div class="overlay">
    <form
      class="dialog stack scene-form"
      role="dialog"
      @submit.prevent="submit"
    >
      <div class="row">
        <Box />
        <h2>{{ initializing ? "新建项目" : "设置项目场景" }}</h2>
        <span class="grow" /><button
          type="button"
          aria-label="关闭"
          @click="$emit('close')"
        >
          <X />
        </button>
      </div>
      <slot />
      <div class="row section">
        <h2>场景与坐标</h2>
        <span class="grow" /><label class="inline"
          ><input type="checkbox" v-model="empty" />空场景</label
        >
      </div>
      <div class="pair">
        <label
          >首个 Job 名称<input v-model.trim="job" required maxlength="100"
        /></label>
        <label
          >场景说明<input
            maxlength="160"
            required
            v-model="description"
            placeholder="例如 空房，门窗关闭"
        /></label>
      </div>
      <label v-if="iqSupported"
        >首个 Job 采集类型
        <select v-model="kind">
          <option value="csi">CSI · 信道状态</option>
          <option value="listen">IQ · 频段监听</option>
          <option value="scheduled">IQ · 定时发射与接收</option>
        </select>
      </label>
      <label
        >模型文件 · GLB 或 STL<input
          type="file"
          accept=".glb,.stl"
          :disabled="empty"
          :required="!empty"
          @change="change"
      /></label>
      <small v-if="empty">仅使用坐标系，当前不会上传模型。</small>
      <div class="pair">
        <label>原点位置<input v-model="origin" required /></label
        ><label
          >地面高程 (m)<input
            type="number"
            step="any"
            v-model.number="ground"
            required
        /></label>
      </div>
      <small>实验坐标系 · +X 北，+Y 东，+Z 上</small>
      <template v-if="file && !empty">
        <div class="pair">
          <label
            >模型单位<select v-model="unit" required>
              <option disabled value="">请选择</option>
              <option>m</option>
              <option>cm</option>
              <option>mm</option>
            </select></label
          >
          <label
            >模型上轴<select v-model="up">
              <option>Y</option>
              <option>Z</option>
            </select></label
          >
        </div>
        <label
          >平移 XYZ (m)
          <div class="trio">
            <input
              v-for="(_, i) in offset"
              :key="i"
              v-model.number="offset[i]"
              type="number"
              step="any"
              required
            /></div
        ></label>
        <div class="pair">
          <label
            >平面旋转 (°)<input
              v-model.number="yaw"
              type="number"
              step="any"
              required /></label
          ><label class="inline"
            ><input type="checkbox" v-model="mirror" />镜像 X</label
          >
        </div>
      </template>
      <button class="primary" :disabled="busy">
        {{ busy ? "保存中…" : initializing ? "创建项目" : "保存项目场景" }}
      </button>
    </form>
  </div>
</template>
<style scoped>
.scene-form {
  width: min(94vw, 620px);
  gap: 14px;
}
.section {
  border-top: 1px solid var(--line);
  padding-top: 14px;
}
.section h2 {
  font-size: 15px;
}
@media (max-width: 540px) {
  .scene-form {
    padding: 16px;
  }
  .scene-form .pair {
    grid-template-columns: 1fr;
  }
}
</style>
