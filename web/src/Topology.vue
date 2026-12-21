<script setup lang="ts">
import { computed } from "vue";
import { Network } from "lucide-vue-next";
import { paths, states, type Inventory, type Connections } from "./devices";
const props = defineProps<{ inventory: Inventory; preview?: Connections }>();
const binding = computed(() => props.inventory.binding);
const chosen = computed(() => binding.value?.devices || props.preview || {});
const roleOf = (id: string) =>
  Object.keys(chosen.value).find((k) => chosen.value[k].device_id === id);
const stateNames: Record<string, string> = {
  configuring: "准备中",
  ready: "会话就绪",
  stopping: "正在释放",
  settling: "静置中",
  arming: "接收准备",
  recording: "测量中",
  draining: "回传中",
  finalizing: "封存中",
  preparing: "自检准备",
  sending: "试发中",
  recovering: "正在恢复",
};
const phase = computed(
  () =>
    props.inventory.trial?.state ||
    binding.value?.run_state ||
    binding.value?.state,
);
const title = computed(() =>
  phase.value
    ? stateNames[phase.value] || "占用中"
    : props.preview
      ? "检查接法 · 尚未占用"
      : "空闲 · 候选接法",
);
const live = computed(() =>
  ["recording", "sending"].includes(phase.value || ""),
);
const held = computed(() => !!binding.value);
const agents = computed(() =>
  props.inventory.nodes.filter((n) => !n.revoked_at),
);
const width = computed(() => Math.max(736, agents.value.length * 204));
const panels = computed(() =>
  props.inventory.devices
    .slice()
    .sort(
      (a, b) =>
        [0, 2, 1].indexOf(a.firmware_id) - [0, 2, 1].indexOf(b.firmware_id),
    )
    .map((b, i) => {
      const role = roleOf(b.device_id),
        link = role ? chosen.value[role] : undefined;
      const x = width.value / 2 + ((i - 1) * width.value) / 3;
      const current = b.links.find(
        (l) => l.node_id === link?.node_id && l.port === link.port,
      );
      const down =
        ["offline", "conflict"].includes(b.state) ||
        (!!link &&
          (!current || !current.available || current.state === "offline"));
      return {
        b,
        role,
        link,
        x,
        down,
        label: b.alias || b.label,
        detail: down
          ? states[b.state]
          : link
            ? paths[link.path] + (link.path === "usb" ? " · " + link.port : "")
            : states[b.state],
      };
    }),
);
const short = (text: string) =>
  text.length > 12 ? text.slice(0, 11) + "…" : text;
const layout = computed(() => {
  const center = width.value / 2,
    all = panels.value;
  const nodes = agents.value.map((n, i) => ({
    ...n,
    x: (width.value * (i + 0.5)) / agents.value.length,
  }));
  const edges: { d: string; k: string; label: string }[] = [];
  const add = (d: string, k: string, label: string) =>
    edges.push({ d, k, label });
  const used = new Set<string>(),
    senders = new Set<string>();
  const tx = all.find((p) => p.role === "tx");
  for (const p of all) {
    if (!p.link || p.down) continue;
    used.add(p.link.node_id);
    if (p.role !== "tx") senders.add(p.link.node_id);
  }
  for (const n of nodes) {
    const on = n.online && held.value && used.has(n.node_id);
    const offset = nodes.length === 1 ? 0 : n.x < center ? -48 : 48;
    const h = center + offset;
    add(
      "M" +
        (h - 10) +
        " 78 C" +
        (h - 10) +
        " 124 " +
        (n.x - 11) +
        " 96 " +
        (n.x - 11) +
        " 148",
      on ? "ctrl" : "idle",
      "Hub → " + n.name + " · 控制",
    );
    if (on && senders.has(n.node_id))
      add(
        "M" +
          (n.x + 11) +
          " 148 C" +
          (n.x + 11) +
          " 96 " +
          (h + 10) +
          " 124 " +
          (h + 10) +
          " 78",
        "back",
        n.name + " → Hub · CSI",
      );
  }
  for (const p of all) {
    for (const [j, l] of p.b.links.entries()) {
      const n = nodes.find((n) => n.node_id === l.node_id);
      if (!n || !["usb", "ethernet"].includes(l.path)) continue;
      const selected =
        held.value &&
        p.link?.node_id === n.node_id &&
        p.link.port === l.port &&
        !p.down;
      const a = n.x + (p.x - center) * 0.22 - 12 + j * 10,
        b = p.x - 13 + j * 10;
      add(
        "M" + a + " 216 C" + a + " 279 " + b + " 263 " + b + " 328",
        selected ? "ctrl" : "idle",
        n.name + " → " + p.label + " · " + paths[l.path] + " · " + l.port,
      );
      if (
        selected &&
        (p.role !== "tx" ||
          all.some((q) => q.link?.path === "cache" && !q.down))
      ) {
        add(
          "M" +
            (b + 25) +
            " 328 C" +
            (b + 25) +
            " 263 " +
            (a + 25) +
            " 279 " +
            (a + 25) +
            " 216",
          "back",
          p.label + " → " + n.name + " · CSI",
        );
      }
    }
    if (!tx || p === tx || !p.link || tx.down || p.down || !tx.link) continue;
    const sign = Math.sign(p.x - tx.x),
      a = tx.x + sign * 95,
      b = p.x - sign * 95;
    const near = Math.abs(tx.x - p.x) < width.value / 2;
    const between = (reverse: boolean, y: number) => {
      const x1 = reverse ? b : a,
        x2 = reverse ? a : b;
      return near
        ? "M" + x1 + " " + y + "H" + x2
        : "M" +
            (reverse ? p.x : tx.x) +
            " 400 Q" +
            center +
            " " +
            (y - 340 + 450) +
            " " +
            (reverse ? tx.x : p.x) +
            " 400";
    };
    const cache = p.link.path === "cache";
    const air =
      tx.link.path === "air" &&
      p.link.node_id === tx.link.node_id &&
      p.role ===
        Object.keys(chosen.value).find(
          (r) => r !== "tx" && chosen.value[r].node_id === tx.link?.node_id,
        );
    add(
      between(false, 354),
      held.value ? "rf" : "idle",
      tx.label + " → " + p.label + " · 测量",
    );
    if (cache || air)
      add(
        between(air, 374),
        held.value ? "ctrl" : "idle",
        air ? "无线控制发射板" : "无线控制缓存板",
      );
    if (cache)
      add(between(true, 388), held.value ? "back" : "idle", "缓存回传至发射板");
  }
  return { nodes, edges };
});
const legend: Record<string, string> = {
  ctrl: "控制",
  rf: "无线测量",
  back: "CSI 回传",
  idle: "候选 / 离线",
};
const mobilePath = (id: string) =>
  agents.value.find((n) => n.node_id === id)?.name || "未在线";
</script>
<template>
  <div class="topology">
    <div class="head">
      <strong><Network />连接拓扑</strong><span class="phase">{{ title }}</span>
    </div>
    <svg
      class="diagram"
      :viewBox="'0 0 ' + width + ' 462'"
      role="img"
      aria-label="Hub、采集节点、板卡控制及信号路径"
    >
      <defs>
        <marker
          v-for="(_, k) in legend"
          :key="k"
          :id="'edge-' + k"
          orient="auto"
          refX="7"
          refY="4"
          markerWidth="7"
          markerHeight="8"
          viewBox="0 0 8 8"
        >
          <path d="M0 0L8 4L0 8Z" :class="k" fill="currentColor" />
        </marker>
      </defs>
      <g v-for="edge in layout.edges" :key="edge.d + edge.label">
        <path
          :d="edge.d"
          :class="[
            edge.k,
            'wire',
            {
              hot:
                (edge.k === 'rf' && live) ||
                (edge.k === 'back' && phase === 'draining'),
            },
          ]"
          :marker-end="'url(#edge-' + edge.k + ')'"
        >
          <title>{{ edge.label }}</title>
        </path>
      </g>
      <g :transform="'translate(' + width / 2 + ' 44)'">
        <rect x="-100" y="-34" rx="13" width="200" height="68" class="hub" />
        <text y="-4" class="hubtext">PC-A · Hub</text>
        <text y="18" class="hubsub">控制与归档</text>
      </g>
      <text
        v-if="!layout.nodes.length"
        :x="width / 2"
        y="186"
        class="secondary"
      >
        等待 Agent 上报，尚无可用接法
      </text>
      <g
        v-for="n in layout.nodes"
        :key="n.node_id"
        :transform="'translate(' + n.x + ' 182)'"
      >
        <title>
          {{ n.name }} ·
          {{
            n.last_seen_at
              ? new Date(n.last_seen_at).toLocaleString()
              : "暂无心跳"
          }}
        </title>
        <rect x="-92" y="-34" width="184" height="68" rx="12" />
        <text y="-4">{{ short(n.name) }}</text>
        <text y="18" :class="['secondary', n.online ? 'back' : 'lost']">
          Agent · {{ n.online ? "在线" : "离线" }}
        </text>
      </g>
      <g
        v-for="p in panels"
        :key="p.b.device_id"
        :transform="'translate(' + p.x + ' 364)'"
      >
        <title>{{ p.label }} · {{ p.detail }}</title>
        <rect
          x="-94"
          y="-36"
          width="188"
          height="72"
          rx="12"
          :class="{ bound: held && p.link && !p.down }"
        />
        <text y="-5" :class="p.role === 'tx' ? 'rf' : 'ctrl'">
          {{ p.role ? (p.role === "tx" ? "Tx" : "Rx " + p.role) + " · " : ""
          }}{{ short(p.label) }}
        </text>
        <text y="18" :class="['secondary', { lost: p.down }]">
          {{ p.detail }}
        </text>
      </g>
    </svg>
    <div class="legend">
      <span v-for="(v, k) in legend" :key="k" :class="k"><i />{{ v }}</span>
    </div>
    <div class="routes">
      <div v-for="p in panels" :key="p.b.device_id">
        <b
          >{{ p.role ? (p.role === "tx" ? "Tx" : "Rx " + p.role) + " · " : ""
          }}{{ p.label }}</b
        >
        <span v-if="p.link"
          >{{ mobilePath(p.link.node_id) }} → {{ paths[p.link.path] }} ·
          {{ p.link.port }}</span
        >
        <span v-else>{{
          p.b.links.map((l) => l.node_name + " · " + l.port).join(" / ") ||
          "暂无接入"
        }}</span>
        <small v-if="p.link && p.role !== 'tx'"
          >CSI → {{ p.link.path === "cache" ? "Tx 桥接 → " : ""
          }}{{ mobilePath(p.link.node_id) }} → Hub</small
        >
        <small v-else-if="p.link?.path === 'air'"
          >USB 接收板 → 无线控制 → Tx</small
        >
        <small v-if="p.down" class="lost">{{ p.detail }}</small>
      </div>
    </div>
  </div>
</template>
<style scoped>
.topology {
  min-width: 0;
  padding: 19px;
  background: var(--panel);
  border-radius: 14px;
  border: 1px solid var(--line);
}
.head,
.head strong,
.legend,
.legend span {
  display: flex;
  align-items: center;
  gap: 8px;
  flex-wrap: wrap;
}
.head {
  justify-content: space-between;
}
.head strong {
  font-size: 17px;
}
.head strong svg {
  height: 20px;
  color: var(--accent);
}
.phase {
  background: var(--soft);
  color: var(--accent);
  font-weight: 600;
  font-size: 12px;
  padding: 6px 10px;
  border-radius: 9px;
}
.diagram {
  width: 100%;
  display: block;
  margin-top: 12px;
}
.wire {
  fill: none;
  stroke: currentColor;
  stroke-width: 2;
  transition: stroke 0.2s;
}
.wire.hot {
  stroke-width: 3;
}
.ctrl {
  color: var(--accent);
}
.rf {
  color: var(--map-tx);
  stroke-dasharray: 6 4;
}
.back {
  color: var(--success);
}
.idle {
  color: var(--map-inactive);
  stroke-dasharray: 3 4;
}
.lost {
  color: var(--bad);
}
rect {
  fill: var(--soft);
  stroke: var(--line);
  stroke-width: 1.5;
}
rect.bound {
  stroke: var(--selection-edge);
  fill: var(--shade);
}
text {
  text-anchor: middle;
  font-weight: 650;
  font-size: 16px;
  fill: currentColor;
}
.secondary {
  font-size: 14px;
  font-weight: 500;
}
.hub {
  fill: var(--bupt);
  stroke: var(--bupt);
}
.hubtext {
  fill: #fff;
}
.hubsub {
  font-size: 14px;
  fill: var(--nav-muted);
}
.legend {
  justify-content: center;
  gap: 16px;
  font-size: 12px;
}
.legend i {
  height: 0;
  border-radius: 0;
  background: none;
  width: 22px;
  border-top: 2px solid currentColor;
}
.legend .rf i {
  border-top-style: dashed;
}
.legend .idle i {
  border-top-style: dotted;
}
.legend .idle {
  color: var(--muted);
}
.routes {
  display: flex;
  flex-direction: column;
  margin-top: 16px;
  font-size: 13px;
  gap: 8px;
}
.routes > div {
  display: flex;
  align-items: center;
  flex-wrap: wrap;
  gap: 4px 12px;
  padding-top: 8px;
  border-top: 1px solid var(--line);
}
.routes span,
.routes small {
  color: var(--secondary);
  font-size: 12px;
}
.routes .lost {
  color: var(--bad);
}
@media (max-width: 650px) {
  .diagram,
  .legend {
    display: none;
  }
  .routes > div {
    display: grid;
  }
}
</style>
