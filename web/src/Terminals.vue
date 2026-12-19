<script setup lang="ts">
import { onMounted, ref } from "vue";
import { RefreshCw } from "lucide-vue-next";
import { action, api, busy, who } from "./api";
type Peer = {
  name: string;
  client_id?: string;
  node_id?: string;
  online?: boolean;
  version: number;
  revoked_at: number | null;
};
const peers = ref<Peer[]>([]),
  name = ref(""),
  kind = ref("client"),
  code = ref(""),
  remove = ref<Peer>(),
  reason = ref("");
async function fetchPeers() {
  const [clients, nodes] = await Promise.all([
    api("access/peers"),
    api("nodes"),
  ]);
  peers.value = [
    ...(who.value?.open_access ? [] : clients.items),
    ...nodes.items,
  ].filter((p) => !p.revoked_at && p.client_id !== who.value?.client_id);
  remove.value = undefined;
}
onMounted(() => action(fetchPeers));
function generate() {
  action(async () => {
    code.value = "";
    code.value = (
      await api("access/invitations", { kind: kind.value, name: name.value })
    ).code;
  });
}
function revoke() {
  action(async () => {
    const p = remove.value!;
    await api(
      (p.node_id ? "nodes/" + p.node_id : "access/peers/" + p.client_id) +
        "/revoke",
      { reason: reason.value },
      "POST",
      p.version,
    );
    await fetchPeers();
  });
}
</script>
<template>
  <div class="stack">
    <div class="row">
      <h2>{{ who?.open_access ? "采集节点" : "终端与采集节点" }}</h2>
      <span class="grow" /><button
        aria-label="刷新终端"
        @click="action(fetchPeers)"
      >
        <RefreshCw />
      </button>
    </div>
    <form v-if="!who?.open_access" class="stack" @submit.prevent="generate">
      <div class="pair">
        <label
          >配对类型<select v-model="kind" @change="code = ''">
            <option value="client">网页终端</option>
            <option value="node">采集节点</option>
          </select></label
        >
        <label
          >配对名称<input
            required
            v-model.trim="name"
            maxlength="100"
            @input="code = ''"
        /></label>
      </div>
      <button class="outline" :disabled="busy || !name">
        生成一次性配对码
      </button>
      <div v-if="code">
        <code>{{ code }}</code><br /><small
          >5 分钟内使用一次。{{
            kind === "node"
              ? "节点名需一致。"
              : "在目标浏览器的终端配对页输入。"
          }}关闭后不再显示。</small
        >
      </div>
    </form>
    <small v-if="who?.open_access"
      >测试模式下，浏览器和采集节点自动接入。操作人用于记录采集与审核。</small
    >
    <small v-else
      >请先确认对应的 HTTPS 入口已启用。配对不会自动开放端口。</small
    >
    <div v-for="p in peers" :key="p.client_id || p.node_id" class="row">
      <span
        >{{ p.name }} ·
        {{
          p.node_id ? (p.online ? "在线节点" : "离线节点") : "网页终端"
        }}</span
      ><span class="grow" /><button
        v-if="!who?.open_access"
        class="link"
        @click="
          remove = p;
          reason = '';
        "
      >
        撤销
      </button>
    </div>
    <form v-if="remove" class="stack" @submit.prevent="revoke">
      <label
        >撤销 {{ remove.name }} 的原因<input v-model.trim="reason" required
      /></label>
      <button class="outline" :disabled="busy || !reason">确认撤销</button>
    </form>
  </div>
</template>
