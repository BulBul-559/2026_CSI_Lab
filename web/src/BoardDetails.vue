<script setup lang="ts">
import { computed, ref } from "vue";
import { Pencil, Check } from "lucide-vue-next";
import { api, action, busy } from "./api";
import type { Board } from "./devices";
const props = defineProps<{ board: Board }>();
const emit = defineEmits<{ reload: [] }>();
const link = computed(() => {
  const active = props.board.links.filter(
    (l) => l.available && l.state !== "offline",
  );
  return (
    active.find((l) => l.info) ??
    active.find((l) => !l.paused && l.state !== "unverified")
  );
});
const info = computed(() => link.value?.info);
const draft = ref(""),
  editing = ref(false),
  revision = ref(0);
function edit() {
  draft.value = props.board.alias || "";
  revision.value = props.board.version;
  editing.value = true;
}
function save() {
  const b = props.board;
  action(async () => {
    await api(
      "devices/" + b.device_id,
      { alias: draft.value.trim() || null, physical_id: b.physical_id },
      "PATCH",
      revision.value,
    );
    editing.value = false;
    emit("reload");
  });
}
const time = (n?: number) => (n ? new Date(n).toLocaleString() : "暂无记录");
</script>
<template>
  <div class="identity">
    <form v-if="editing" @submit.prevent="save">
      <input
        aria-label="板卡别名"
        maxlength="32"
        v-model="draft"
        placeholder="留空恢复原名称"
      />
      <button class="outline" :disabled="busy"><Check />保存</button
      ><button type="button" @click="editing = false">取消</button>
    </form>
    <div v-else class="ident">
      <span>{{ board.physical_id || "物理标识未上报" }}</span>
      <button
        class="link"
        @click="edit"
        :disabled="!board.physical_id || board.state === 'conflict'"
        :title="board.physical_id ? '按物理标识保存' : '等待板端 INFO 身份应答'"
      >
        <Pencil />改别名
      </button>
    </div>
    <p v-if="link?.protocol_issue" class="compatibility" role="status">
      {{ link.protocol_issue }}
    </p>
    <details>
      <summary>固件 {{ info?.firmware || "未上报" }} · 设备详情</summary>
      <dl>
        <dt>构建</dt>
        <dd>{{ info?.build_id || "未上报" }} {{ info?.built_at }}</dd>
        <dt>启动</dt>
        <dd>{{ info?.boot_id || "未上报" }}</dd>
        <dt>运行 / 复位码</dt>
        <dd>
          {{
            info
              ? Math.floor(info.uptime_ms / 1000) + " 秒 / " + info.reset_reason
              : "未上报"
          }}
        </dd>
        <dt>PSRAM</dt>
        <dd>
          {{
            info ? (info.psram_bytes / 1048576).toFixed(1) + " MiB" : "未上报"
          }}
        </dd>
        <dt>缓存槽</dt>
        <dd>{{ info?.slots ?? "未上报" }}</dd>
        <dt>协议</dt>
        <dd>
          {{
            info?.protocols
              .map((p) => (p === 3 ? "RANGE v3" : "v" + p))
              .join("、") || "未上报"
          }}
        </dd>
        <dt>频段</dt>
        <dd>{{ info ? info.bands.join(" / ") + " GHz" : "未上报" }}</dd>
        <dt>PHY 编号</dt>
        <dd>{{ info?.modes.join(" · ") || "未上报" }}</dd>
        <dt>回传与控制</dt>
        <dd>{{ info?.paths.join(" / ") || "未上报" }}</dd>
        <dt>最近成功</dt>
        <dd>{{ time(board.last_success) }}</dd>
        <dt>最近异常</dt>
        <dd>{{ time(board.last_fault?.at) }} {{ board.last_fault?.fault }}</dd>
      </dl>
    </details>
  </div>
</template>
<style scoped>
.compatibility {
  margin: 8px 0;
  padding: 8px 10px;
  border-radius: 8px;
  background: var(--bad-bg);
  color: var(--bad);
  line-height: 1.55;
}
.identity {
  margin-top: 10px;
  font-size: 13px;
  color: var(--secondary);
}
.ident,
form {
  display: flex;
  gap: 6px;
  align-items: center;
  justify-content: space-between;
}
.ident span,
dd {
  font-variant-numeric: tabular-nums;
}
form input {
  flex: 1;
  min-width: 80px;
}
button {
  font-size: 13px;
  white-space: nowrap;
}
summary {
  cursor: pointer;
  font-weight: 600;
  color: var(--ink);
  padding: 8px 0;
}
dl {
  display: grid;
  grid-template-columns: auto minmax(0, 1fr);
  gap: 8px;
  padding: 10px;
  background: var(--soft);
  border-radius: 9px;
  margin: 0;
}
dd {
  margin: 0;
  color: var(--ink);
}
</style>
