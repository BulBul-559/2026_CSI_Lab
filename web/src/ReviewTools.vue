<script setup lang="ts">
import { ref } from "vue";
import { api, busy, action, type XYZ } from "./api";
export type Note = {
  annotation_id: string;
  display_name: string;
  note: string;
  role: string | null;
  xyz_m: XYZ | null;
  created_at: number;
};
const props = defineProps<{
  group: {
    package_id: string;
    version: number;
    target_count: number;
    items: { role: string }[];
  };
  notes: Note[];
  canEvaluate: boolean;
  reload: () => Promise<void>;
}>();
const first = ref(1),
  last = ref(props.group.target_count),
  reference = ref<number | "">("");
const note = ref(""),
  role = ref(""),
  adjust = ref(false),
  coords = ref<(number | "")[]>(["", "", ""]);
async function submit(path: string, data: unknown) {
  await api(
    "packages/" + props.group.package_id + "/" + path,
    data,
    "POST",
    props.group.version,
  );
  await props.reload();
}
async function append() {
  await submit("annotations", {
    note: note.value,
    role: role.value || null,
    xyz_m: role.value && adjust.value ? coords.value : null,
    prior_annotation_id: props.notes.at(-1)?.annotation_id ?? null,
  });
  note.value = "";
  adjust.value = false;
}
</script>
<template>
  <details>
    <summary>复算质检与现场标注 · {{ notes.length }} 条标注</summary>
    <form
      v-if="canEvaluate"
      class="line"
      @submit.prevent="
        action(() =>
          submit('quality', { first, last, reference: reference || null }),
        )
      "
    >
      <label
        >起始包<input
          type="number"
          required
          min="1"
          :max="group.target_count"
          v-model.number="first"
      /></label>
      <label
        >结束包<input
          type="number"
          required
          :min="first"
          :max="group.target_count"
          v-model.number="last"
      /></label>
      <label
        >参考包<input
          type="number"
          :min="first"
          :max="last"
          placeholder="中间包"
          v-model.number="reference"
      /></label>
      <button :disabled="busy">重新质检</button>
      <small>按正式片段的包序位计算。已提交的审核仍引用原报告。</small>
    </form>
    <p v-for="n in notes" :key="n.annotation_id">
      {{ new Date(n.created_at).toLocaleString() }} · {{ n.display_name }} ·
      {{ n.role || "整组" }}
      {{ n.xyz_m ? "(" + n.xyz_m.join(", ") + ") m" : "" }}　{{ n.note }}
    </p>
    <form class="line" @submit.prevent="action(append)">
      <label
        >标注对象<select v-model="role">
          <option value="">整组</option>
          <option value="tx">发射机</option>
          <option v-for="i in group.items" :value="i.role" :key="i.role">
            接收 {{ i.role }}
          </option>
        </select></label
      >
      <label v-if="role"
        ><input type="checkbox" v-model="adjust" />更正坐标</label
      >
      <template v-if="role && adjust"
        ><label v-for="(axis, i) in ['X', 'Y', 'Z']" :key="axis"
          >{{ axis }} (m)<input
            type="number"
            step="any"
            required
            v-model.number="coords[i]" /></label
      ></template>
      <input
        required
        v-model.trim="note"
        aria-label="现场说明"
        placeholder="现场说明或更正原因"
      />
      <button :disabled="busy || !note">追加标注</button>
    </form>
    <small
      >更正用于后续发布的实测坐标。计划、原始记录和已发布文件保持不变。</small
    >
  </details>
</template>
<style scoped>
details {
  margin: 12px 0;
}
input[type="number"] {
  width: 96px;
}
p,
form {
  margin: 10px 0;
  overflow-wrap: anywhere;
}
label {
  display: flex;
  align-items: center;
  gap: 6px;
}
.line {
  display: flex;
  align-items: center;
  gap: 12px;
  flex-wrap: wrap;
}
</style>
