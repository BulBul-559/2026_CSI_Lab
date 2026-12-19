<script setup lang="ts">
import { ref } from "vue";
import { X, Box } from "lucide-vue-next";
import { api, busy, action } from "./api";
const props = defineProps<{ save: (data: any) => Promise<void> }>();
defineEmits(["close"]);
const description = ref("");
const unit = ref("m"),
  up = ref("Y"),
  origin = ref("房间坐标原点"),
  ground = ref(0),
  direction = ref("");
const lengths = ref([0, 0]),
  offset = ref([0, 0, 0]);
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
    let model_asset_id = null,
      registration = null;
    if (file.value) {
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
        check_lengths_m: lengths.value,
        direction_check: direction.value,
      };
    }
    await props.save({
      description: description.value,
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
    <form class="dialog stack" @submit.prevent="submit">
      <div class="row">
        <Box />
        <h2>新建场景版本</h2>
        <span class="grow" /><button
          type="button"
          aria-label="关闭"
          @click="$emit('close')"
        >
          <X />
        </button>
      </div>
      <label
        >场景说明<input
          required
          v-model="description"
          placeholder="例如 空房，门窗关闭"
      /></label>
      <label
        >模型文件 · 可选<input type="file" accept=".glb,.stl" @change="change"
      /></label>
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
      <template v-if="file">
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
        <label
          >两段已核对的长度 (m)
          <div class="pair">
            <input
              v-for="(_, i) in lengths"
              :key="i"
              type="number"
              required
              step="any"
              min="0.00001"
              v-model.number="lengths[i]"
            /></div
        ></label>
        <label
          >方向核验依据<input
            v-model="direction"
            required
            placeholder="例如 北侧有两扇门"
        /></label>
      </template>
      <button class="primary" :disabled="busy">
        {{ busy ? "保存中…" : "保存场景版本" }}
      </button>
    </form>
  </div>
</template>
