<script setup lang="ts">
import CalibrationCard from "./CalibrationCard.vue";
import { computed, onMounted, ref } from "vue";
import {
  Cpu,
  Network,
  Server,
  UsersRound,
  Cable,
  Wifi,
  RefreshCw,
  Radio,
} from "lucide-vue-next";
import { api, action, busy, who, iqSupported } from "./api";
import BoardDetails from "./BoardDetails.vue";
import BoardMode from "./BoardMode.vue";
import DeviceCheck from "./DeviceCheck.vue";
import Topology from "./Topology.vue";
import type { Connections } from "./devices";
import type { Capabilities } from "./planning";
import {
  useInventory,
  refreshInventory,
  type BoardLink,
  cacheTarget,
  paths,
  states,
  verifyCache,
  onlineLinks,
  type Board,
} from "./devices";
const { data, loading, issue, reload } = useInventory();
const preview = ref<Connections>();
const limit = ref<number>();
const operators = ref<
  {
    operator_id: string;
    display_name: string;
    is_default: number;
    active: number;
  }[]
>([]);
const checking = ref(""),
  message = ref("");
const localManagement = ["127.0.0.1", "localhost", "[::1]"].includes(
  location.hostname,
);
const adapter = ref<string>();
const applied = ref("");
function applyAdapter() {
  action(async () => {
    if (adapter.value === undefined) return;
    await api("network", { adapter: adapter.value });
    applied.value = "已保存，正在核对网卡和访问地址。";
    adapter.value = undefined;
    window.setTimeout(() => {
      applied.value = "";
      void reload();
    }, 3200);
  });
}
const querying = ref(false);
async function query() {
  querying.value = true;
  message.value = "";
  try {
    message.value = await refreshInventory();
    await refresh();
  } finally {
    querying.value = false;
  }
}
function presenceLabel(l: BoardLink) {
  const p = l.presence;
  if (!p || !l.available) return "";
  if (l.paused) return "会话占用中，已暂停空闲探测";
  if (data.value && data.value.at - p.at > 6000)
    return "无线状态已超时，请刷新";
  if (
    p.awaiting_wireless &&
    l.state === "unverified" &&
    p.result === "heartbeat"
  )
    return "有线连接已断开，等待新的无线心跳或询问应答";
  const result: Record<string, string> = {
    reply: "本次询问已应答",
    heartbeat: "收到主动心跳",
    timeout:
      l.state === "offline"
        ? "询问无应答，请检查供电和距离"
        : "心跳中断，正在重试",
    busy: "桥接板忙，等待空闲",
    no_bridge: "无可用的有线桥接板",
    bridge_error: "无法读取桥接板，请检查连接",
    unsupported: "桥接固件未支持无线心跳",
  };
  return [
    result[p.result],
    p.via,
    p.seen_at ? "最近在线 " + age(p.seen_at) : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
const nodes = computed(
  () => data.value?.nodes.filter((n) => !n.revoked_at) || [],
);
const count = computed(() => nodes.value.filter((n) => n.online).length);
const ether: Record<string, string> = {
  up: "已连接 · INFO 应答",
  no_reply: "未收到板端应答",
  no_interface: "直连网卡不可用",
  unsupported: "此节点未配置网口检测",
};
function age(time?: number | null) {
  if (!time || !data.value) return "未上报";
  const elapsed = Math.max(0, Math.floor((data.value.at - time) / 1000));
  if (elapsed < 2) return "刚刚";
  if (elapsed < 60) return elapsed + " 秒前";
  if (elapsed < 3600) return Math.floor(elapsed / 60) + " 分钟前";
  return new Date(time).toLocaleString();
}
function ethernet(b: Board) {
  const found = nodes.value.filter(
    (n) =>
      n.online && (n.ethernet || b.links.some((l) => l.node_id === n.node_id)),
  );
  return (
    found
      .map((n) => {
        if (!n.ethernet || !n.scanned_at) return n.name + " · 未检测";
        const stale =
          data.value && data.value.at - n.scanned_at > data.value.fresh_ms;
        return (
          n.name +
          " · " +
          (stale ? "上次检测为" : "") +
          ether[n.ethernet] +
          "（" +
          age(n.scanned_at) +
          "）"
        );
      })
      .join("；") || "无在线节点报告网口状态"
  );
}
async function refresh() {
  await Promise.all([
    reload(),
    api<Capabilities>("capabilities").then(
      (c) => (limit.value = c.cache_limit),
    ),
    api("operators").then((o) => (operators.value = o.items)),
  ]);
}
function probe(board: Board) {
  action(async () => {
    if (!data.value) return;
    checking.value = board.device_id;
    message.value = "";
    try {
      await verifyCache(board, data.value);
      message.value = board.label + " 无线缓存应答正常，已结束检测。";
    } finally {
      checking.value = "";
    }
  });
}
onMounted(() => action(refresh));
</script>
<template>
  <main class="manage">
    <header>
      <div>
        <h1>设备与人员管理</h1>
        <p>集中查看板卡接入方式、上位机心跳与操作人。</p>
      </div>
      <div class="refresh">
        <small
          >{{
            data
              ? "更新于 " + new Date(data.at).toLocaleTimeString()
              : "读取设备…"
          }}
          · 每 2 秒刷新</small
        >
        <button
          type="button"
          class="outline"
          @click="action(query)"
          :disabled="loading || busy"
        >
          <RefreshCw />{{ querying ? "询问中…" : "刷新" }}
        </button>
      </div>
    </header>
    <p v-if="issue" role="alert">无法获取实时状态 · {{ issue }}</p>
    <p v-if="message" role="status">{{ message }}</p>
    <template v-if="data">
      <details class="lan" v-if="data.network">
        <summary>
          <Network /> 局域网与手机访问
          <small>{{ data.network.active?.address || "未连接" }}</small>
        </summary>
        <div class="lanBody">
          <div>
            <b v-if="data.network.active"
              >PC-A · {{ data.network.active.name }} ·
              {{ data.network.active.address }}</b
            >
            <p v-if="data.network.issue" role="alert">
              {{ data.network.issue }}
            </p>
            <template v-if="localManagement">
              <div class="adapterRow">
                <select
                  aria-label="Hub 网卡"
                  :value="adapter ?? data.network.adapter"
                  @change="adapter = ($event.target as HTMLSelectElement).value"
                >
                  <option value="">自动选择局域网网卡</option>
                  <option
                    v-if="
                      data.network.adapter &&
                      !data.network.adapters.some(
                        (a) => a.name === data?.network?.adapter,
                      )
                    "
                    :value="data.network.adapter"
                  >
                    {{ data.network.adapter }} · 已断开
                  </option>
                  <option
                    v-for="a in data.network.adapters"
                    :key="a.address"
                    :value="a.name"
                  >
                    {{ a.name }} · {{ a.address }}
                  </option>
                </select>
                <button
                  class="primary"
                  :disabled="
                    busy ||
                    adapter === undefined ||
                    !!data.binding ||
                    !!data.trial
                  "
                  @click="applyAdapter"
                >
                  应用
                </button>
              </div>
              <small>{{
                applied ||
                (data.binding || data.trial
                  ? "请先结束会话或试发。"
                  : "仅在可信网络使用。切换网卡后，请用新地址打开网页。")
              }}</small>
            </template>
            <small v-else>请在 PC-A 本机管理页选择网卡。</small>
            <p v-if="data.network.active">
              节点端口 {{ data.network.node_port }} ·
              {{
                data.network.discovery
                  ? "自动发现已开启"
                  : "发现不可用，请在 MiniHost 手动指定地址"
              }}
            </p>
            <p v-if="data.network.url">
              手机访问 <a :href="data.network.url">{{ data.network.url }}</a>
            </p>
          </div>
          <img
            v-if="data.network.qr"
            width="150"
            height="150"
            alt="手机访问二维码"
            :src="data.network.qr"
          />
        </div>
      </details>
      <div class="desk">
        <Topology :inventory="data" :preview="preview" />
        <DeviceCheck :inventory="data" @preview="preview = $event" />
      </div>
      <h2>
        <Cpu />ESP 板卡 <small>{{ data.devices.length }} 台</small>
      </h2>
      <div class="boards">
        <section v-for="b in data.devices" :key="b.device_id">
          <div class="title">
            <h3>{{ b.alias || b.label }}</h3>
            <span class="pill" :class="b.state">{{ states[b.state] }}</span>
          </div>
          <small
            >{{ b.label }} · 固件 ID {{ b.firmware_id }} · ESP32-{{
              b.model
            }}</small
          >
          <BoardDetails :board="b" @reload="reload" />
          <BoardMode
            v-if="localManagement && iqSupported"
            :device-id="b.device_id"
            :name="b.alias || b.label"
          />
          <template
            v-for="link in b.links.filter(
              (l, i, all) =>
                l.presence &&
                all.findIndex((x) => x.presence && x.node_id === l.node_id) ===
                  i,
            )"
            :key="link.node_id"
          >
            <p
              v-if="presenceLabel(link)"
              :class="{ failed: link.state === 'offline' }"
            >
              <Radio /> {{ presenceLabel(link) }}
            </p>
          </template>
          <p v-if="!b.links.length" class="detail">没有采集节点报告这块板卡</p>
          <div class="detail" v-for="l in b.links" :key="l.node_id + l.path">
            <div class="title">
              <b
                ><Wifi v-if="l.path === 'cache' || l.path === 'air'" /><Cable
                  v-else
                />{{ paths[l.path] }}</b
              >
              <span :class="{ failed: !l.available }"
                >{{ l.node_name }}{{ l.available ? "" : " · 离线" }}</span
              >
            </div>
            <p v-if="b.state === 'conflict'" class="evidence">
              <template v-if="l.info">
                {{ l.info.physical_id }} · {{ l.info.idle ? "空闲" : "忙碌"
                }}<br />
                启动 {{ l.info.boot_id }} · 固件 {{ l.info.firmware }} · 构建
                {{ l.info.build_id }} · 协议
                {{ l.info.protocols.join(" / ") || "未知" }}
              </template>
              <template v-else>物理标识未上报</template>
            </p>
            <small
              >{{ l.port
              }}<template v-if="l.path === 'cache' && limit">
                · 无线缓存目标上限 {{ cacheTarget([l], limit) }} 包</template
              ></small
            >
            <p v-if="l.check?.ok">
              板端应答 · {{ age(l.check.at)
              }}<span v-if="l.check.temperature != null">
                · {{ l.check.temperature.toFixed(1) }} ℃</span
              ><span v-if="l.check.capacity">
                · 板端容量 {{ l.check.capacity }} 包{{
                  limit && l.check.capacity > limit ? "（含冗余空间）" : ""
                }}</span
              >
            </p>
            <p v-else-if="l.check" class="failed">
              上次组合校验失败 · {{ age(l.check.at) }}<br />{{ l.check.error }}
            </p>
            <p v-else-if="!l.presence && l.path === 'cache'">
              接收候选，连接时通过有线发射板核验。
            </p>
            <p v-else-if="!l.presence && l.path === 'air'">
              发射候选，连接时由 USB 接收板核验 CSI。
            </p>
            <p v-else-if="l.path === 'usb'">连接会话时核验串口与固件。</p>
          </div>
          <p v-if="b.state === 'conflict'" class="node-issue">
            {{ b.conflict_reason || "请解除重复的设备归属后再连接。" }}
          </p>
          <button
            v-if="onlineLinks(b).some((l) => l.path === 'cache')"
            title="空闲时通过有线发射板重新配置并检查缓存，不发起录制"
            :disabled="busy"
            class="outline"
            @click="probe(b)"
          >
            <Radio />{{
              checking === b.device_id ? "正在核验…" : "核验无线缓存"
            }}
          </button>
          <div v-if="b.model === 'S31'" class="detail">
            <b><Network />RJ45 直连</b>
            <p>{{ ethernet(b) }}</p>
          </div>
        </section>
      </div>
      <p class="note">
        空闲无线板约每 2
        秒发一次心跳。刷新会主动询问，连续无应答显示离线。会话期间暂停探测。核验无线缓存会重新配置空闲板卡并清空临时缓存。
      </p>
      <CalibrationCard />
      <h2>
        <Server />分布式上位机
        <small>{{ count }} / {{ nodes.length }} 在线</small>
      </h2>
      <section class="nodes">
        <div v-for="n in nodes" :key="n.node_id" class="node">
          <div class="title">
            <h3>{{ n.name }}</h3>
            <span class="pill" :class="n.online ? 'verified' : 'offline'">{{
              n.online ? "在线" : "离线"
            }}</span>
          </div>
          <div>Agent {{ n.driver || "未上报" }}</div>
          <div v-if="n.protocol_issue" class="node-issue" role="alert">
            {{ n.protocol_issue }}
          </div>
          <div v-else-if="n.online && n.readout_protocol">
            回传 · RANGE v{{ n.readout_protocol }}
          </div>
          <div v-if="n.peer_ip">
            {{ n.online ? "当前 IP" : "上次 IP" }} · {{ n.peer_ip }}
          </div>
          <div>心跳 · {{ age(n.last_seen_at) }}</div>
          <div class="ports">
            <span v-for="d in n.devices" :key="d.port"
              >{{
                data.devices.find((b) => b.firmware_id === d.firmware_id)
                  ?.alias ||
                data.devices.find((b) => b.firmware_id === d.firmware_id)?.label
              }}
              · {{ d.port }}</span
            ><small v-if="!n.devices.length">未检测到板卡</small>
          </div>
        </div>
        <p v-if="!nodes.length">暂无采集节点</p>
      </section>
      <p class="note">
        心跳超过 {{ data.lease_ms / 1000 }} 秒或 Hub
        实例已变更时按离线处理。离线节点显示最后一次上报的接口。
      </p>
    </template>
    <h2>
      <UsersRound />操作人 <small>{{ operators.length }} 人</small>
    </h2>
    <section class="people">
      <div v-for="o in operators" :key="o.operator_id">
        <b>{{ o.display_name }}</b>
        <span v-if="o.operator_id === who?.operator_id" class="pill current"
          >当前操作人</span
        >
        <small v-if="o.is_default">默认</small
        ><small>{{ o.operator_id }}</small>
      </div>
    </section>
  </main>
</template>
<style scoped>
.desk {
  display: grid;
  grid-template-columns: minmax(0, 1fr) minmax(340px, 36%);
  gap: 16px;
  align-items: start;
  margin-top: 22px;
}
@media (max-width: 980px) {
  .desk {
    grid-template-columns: minmax(0, 1fr);
  }
}
.pill.offline {
  color: var(--bad);
  background: var(--bad-bg);
}
.manage {
  max-width: 1220px;
  margin: 0 auto;
  padding: 32px 22px 56px;
  overflow-wrap: anywhere;
}
.manage header,
.title,
.refresh,
.people > div {
  display: flex;
  align-items: center;
  justify-content: space-between;
  gap: 10px;
  flex-wrap: wrap;
}
.manage h1,
.manage h3,
.manage p {
  margin: 0;
}
.manage p,
.manage small {
  color: var(--muted);
}
.manage p {
  font-size: 13px;
  margin-top: 6px;
}
.manage h2,
.manage b {
  display: flex;
  gap: 9px;
  align-items: center;
}
.manage h2 {
  margin: 30px 0 14px;
  font-size: 18px;
}
.manage h2 small {
  font-weight: 500;
}
.manage h2 svg,
.manage b svg,
.manage p svg {
  color: var(--accent);
  width: 19px;
  height: 19px;
}
.manage p svg {
  vertical-align: middle;
  color: currentColor;
  width: 16px;
  height: 16px;
}
.manage h3 {
  font-size: 18px;
}
.boards {
  display: grid;
  grid-template-columns: repeat(auto-fit, minmax(min(100%, 290px), 1fr));
  gap: 16px;
}
.manage section {
  border: 1px solid var(--line);
  border-radius: 14px;
  background: var(--panel);
  padding: 19px 21px;
  min-width: 0;
}
.pill {
  display: inline-flex;
  align-items: center;
  gap: 6px;
  padding: 4px 10px;
  font-size: 12px;
  font-weight: 600;
  border-radius: 20px;
  background: var(--soft);
  color: var(--secondary);
}
.pill:before {
  content: "";
  width: 7px;
  height: 7px;
  background: currentColor;
  border-radius: 50%;
}
.current {
  background: var(--shade);
  color: var(--accent);
}
.node-issue {
  border-inline-start: 3px solid var(--bad);
  padding: 8px 12px;
  color: var(--bad);
  background: var(--bad-bg);
}
.verified,
.detected {
  background: var(--success-bg);
  color: var(--success);
}
.unverified {
  background: var(--warn-bg);
  color: var(--warm);
}
.conflict {
  background: var(--bad-bg);
  color: var(--bad);
}
.detail {
  padding: 14px 0 4px;
  margin-top: 14px;
  border-top: 1px solid var(--line);
}
.evidence {
  overflow-wrap: anywhere;
}
.manage .failed,
.manage [role="alert"] {
  color: var(--bad);
}
.manage .note {
  margin-top: 12px;
}
.boards button {
  margin-top: 12px;
}
.node {
  display: grid;
  grid-template-columns: 1fr 0.7fr 1fr 1.65fr;
  gap: 26px;
  align-items: center;
}
.ports {
  display: flex;
  gap: 7px;
  flex-wrap: wrap;
}
.ports span {
  background: var(--soft);
  border-radius: 6px;
  padding: 4px 8px;
  font-size: 13px;
}
.people > div {
  justify-content: flex-start;
}
.people > div + div,
.node + .node {
  margin-top: 16px;
  padding-top: 16px;
  border-top: 1px solid var(--line);
}
@media (max-width: 880px) {
  .node {
    grid-template-columns: 1fr 1fr;
    gap: 8px;
  }
  .node .title,
  .ports {
    grid-column: 1/-1;
  }
  .manage {
    padding: 22px 14px;
  }
}
.lan {
  background: var(--panel);
  border: 1px solid var(--line);
  border-radius: 12px;
  padding: 12px 16px;
  overflow-wrap: anywhere;
}
.lan summary {
  cursor: pointer;
  font-weight: 600;
  color: var(--accent);
}
.lan summary svg {
  vertical-align: middle;
  width: 18px;
}
.lanBody,
.adapterRow {
  display: flex;
  align-items: center;
  gap: 12px;
}
.lanBody {
  justify-content: space-between;
  flex-wrap: wrap;
  margin-top: 12px;
}
.lanBody > div {
  min-width: 0;
  display: grid;
  gap: 6px;
}
.adapterRow select {
  flex: 1;
}
.lanBody img {
  image-rendering: pixelated;
  margin-inline: auto;
}
</style>
