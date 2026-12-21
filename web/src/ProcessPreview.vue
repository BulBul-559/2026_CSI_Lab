<script setup lang="ts">
import CalibrationCard from "./CalibrationCard.vue";
import { ref, watch } from "vue";
import { action, api, busy } from "./api";
import ResponsePlot from "./ResponsePlot.vue";
const templateOK = ref(false);
const props = defineProps<{ id: string; total: number }>();
const opts = ref({
  align: false,
  slope: false,
  template: false,
  normalize: false,
});
const options = [
  ["align", "公共相位"],
  ["slope", "去斜率"],
  ["template", "模板补偿"],
  ["normalize", "归一幅度"],
] as const;
const first = ref(1),
  last = ref(props.total),
  packet = ref(1),
  strategy = ref("manual"),
  result = ref();
watch([first, last, packet, strategy, opts], () => (result.value = undefined), {
  deep: true,
});
function preview() {
  action(async () => {
    const data = {
      strategy: strategy.value,
      first: first.value,
      last: last.value,
      processing: { ...opts.value },
      packet: strategy.value === "manual" ? packet.value : null,
    };
    const reply = await api("packages/" + props.id + "/preview", data);
    result.value = reply;
  });
}
</script>
<template>
  <details class="processing">
    <summary>后处理预览 · 对照原始频响</summary>
    <CalibrationCard
      :path="'packages/' + id"
      :enabled="opts.template"
      @compatible="templateOK = $event"
    />
    <fieldset :disabled="busy">
      <div class="line">
        <label
          >起始包<input
            type="number"
            min="1"
            :max="total"
            v-model.number="first"
        /></label>
        <label
          >结束包<input
            type="number"
            :min="first"
            :max="total"
            v-model.number="last"
        /></label>
        <label
          >帧策略<select v-model="strategy">
            <option value="manual">锁定实测包</option>
            <option value="auto">自动代表帧</option>
            <option value="mean">合成均值</option>
          </select></label
        >
        <label v-if="strategy === 'manual'"
          >包序位<input
            type="number"
            :min="first"
            :max="last"
            v-model.number="packet"
        /></label>
        <label class="check" v-for="[key, name] in options"
          ><input type="checkbox" v-model="opts[key]" />{{ name }}</label
        >
        <button
          class="outline"
          :disabled="opts.template && !templateOK"
          @click="preview"
        >
          计算对照
        </button>
      </div>
    </fieldset>
    <small
      >按共同事件计数，从 1
      开始。去斜率会消除线性传播时延，模板可能包含参考环境的多径。{{
        strategy === "mean" && !opts.align ? "未对齐的复数均值可能相消。" : ""
      }}</small
    >
    <template v-if="result">
      <p v-if="result.event">
        第 {{ result.event.window_no }} 包 · 发射序号 #{{ result.event.seq }} ·
        {{ result.event.tx_us }} μs
      </p>
      <p v-else>{{ result.contributors.length }} 包等权合成，无单一实测包</p>
      <div class="profiles">
        <div v-for="(v, r) in result.links" :key="r">
          <b>{{ r }} 路</b> · 相关 P05
          {{ v.before.correlation?.p05.toFixed(4) ?? "不可评估" }} →
          {{ v.after.correlation?.p05.toFixed(4) ?? "不可评估" }}
          <ResponsePlot
            :raw="v.raw"
            :result="v.result"
            :freq="result.frequencies_hz"
          />
        </div></div
    ></template>
  </details>
</template>
<style scoped>
summary {
  cursor: pointer;
  color: var(--accent);
  font-weight: 600;
}
fieldset {
  margin: 0;
  padding: 10px 0;
  border: none;
  min-width: 0;
}
input[type="number"] {
  width: 82px;
}
.profiles {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(440px, 100%), 1fr));
  gap: 16px;
}
.profiles > div {
  min-width: 0;
  background: var(--soft);
  padding: 12px;
  border-radius: 8px;
}
p {
  margin: 10px 0;
}
</style>
