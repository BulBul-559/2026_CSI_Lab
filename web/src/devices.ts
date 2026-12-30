import { onMounted, onUnmounted, ref } from "vue";
import { api } from "./api";
import type { Device, Setup } from "./planning";

export const paths: Record<string, string> = {
  usb: "USB 有线",
  ethernet: "RJ45 有线",
  cache: "无线缓存",
  air: "无线控制",
};
export const states = {
  verified: "在线 · 已应答",
  detected: "在线 · 已检测",
  unverified: "待核验",
  offline: "离线",
  conflict: "设备冲突",
};
type State = keyof typeof states;
export type BoardInfo = {
  physical_id: string;
  firmware: string;
  build_id: string;
  built_at: string | null;
  boot_id: string;
  uptime_ms: number;
  reset_reason: number;
  psram_bytes: number;
  slots: number | null;
  protocols: number[];
  bands: string[];
  modes: number[];
  paths: string[];
  idle: boolean;
};
export type Binding = {
  device_id: string;
  firmware_id: number;
  node_id: string;
  path: string;
  port: string;
};
export type Connections = Record<string, Binding>;
export type BoardLink = {
  info?: BoardInfo | null;
  protocol_issue?: string | null;
  port: string;
  path: string;
  node_id: string;
  node_name: string;
  available: boolean;
  paused?: boolean;
  presence?: {
    result: string;
    via?: string;
    manual: boolean;
    misses: number;
    seen_at?: number | null;
    awaiting_wireless?: boolean;
    at: number;
  };
  state: State;
  cache_capacity?: number | null;
  check: {
    at: number;
    ok: boolean;
    capacity?: number;
    temperature?: number;
    error: string;
  } | null;
};
export type Board = Device & {
  state: State;
  conflict_reason?: string;
  links: BoardLink[];
  alias?: string;
  physical_id?: string;
  version: number;
  last_success?: number;
  last_fault?: { at: number; fault: string };
};
type Node = {
  peer_ip?: string | null;
  completed_refresh?: string;
  node_id: string;
  name: string;
  online: boolean;
  last_seen_at: number | null;
  driver: string | null;
  protocol_issue?: string | null;
  readout_protocol?: number | null;
  revoked_at: number | null;
  ethernet: "up" | "no_interface" | "no_reply" | "unsupported" | null;
  scanned_at: number | null;
  devices: { firmware_id: number; port: string }[];
};
export type Inventory = {
  network?: {
    adapters: { name: string; address: string }[];
    active?: { name: string; address: string };
    adapter: string;
    hostname?: string;
    issue?: string;
    discovery?: boolean;
    url?: string;
    qr?: string;
    node_port?: number;
  };
  binding?: {
    session_id: string;
    state: string;
    run_state: string | null;
    devices: Connections;
  } | null;
  trial?: {
    device_check_id: string;
    state: string;
    invalid_reason?: string;
  } | null;
  nodes: Node[];
  devices: Board[];
  at: number;
  lease_ms: number;
  fresh_ms: number;
};
const data = ref<Inventory>(),
  issue = ref(""),
  loading = ref(false);
let subscribers = 0,
  timer = 0;
export async function reload() {
  if (loading.value) return;
  loading.value = true;
  try {
    data.value = await api<Inventory>("inventory");
    issue.value = "";
  } catch (e) {
    issue.value = (e as Error).message;
    data.value = undefined;
  } finally {
    loading.value = false;
  }
}
export function useInventory() {
  onMounted(() => {
    if (++subscribers === 1) {
      void reload();
      timer = window.setInterval(reload, 2000);
    }
  });
  onUnmounted(() => {
    if (--subscribers === 0) {
      window.clearInterval(timer);
      data.value = undefined;
    }
  });
  return { data, issue, loading, reload };
}

export function onlineLinks(b?: Board) {
  return !b || b.state === "conflict"
    ? []
    : b.links.filter((l) => l.available && l.state !== "offline");
}

export async function refreshInventory() {
  const { pending, skipped } = await api<{
    pending: Record<string, string>;
    skipped: string[];
  }>("inventory/refresh", {});
  const deadline = Date.now() + 5500;
  do {
    await reload();
    if (
      Object.entries(pending).every(([id, token]) =>
        data.value?.nodes.some(
          (n) => n.node_id === id && n.completed_refresh === token,
        ),
      )
    )
      return skipped.length
        ? skipped.join("、") + " 正在使用或未支持主动询问，已读取最近状态。"
        : Object.keys(pending).length
          ? "已完成本次设备询问"
          : "没有在线采集节点";
    await new Promise((resolve) => window.setTimeout(resolve, 260));
  } while (Date.now() < deadline);
  return "节点尚未返回本次询问结果，请检查连接或会话占用情况。";
}

// Display a snapshot only. The Hub resolves actual paths again on connect.
type Selection = Pick<Setup, "tx_device_id"> & { rx: { device_id: string }[] };
export function inspect(set: Selection, info?: Inventory) {
  const links = new Map<string, BoardLink>();
  const warnings: string[] = [],
    cached: BoardLink[] = [],
    labels: string[] = [];
  if (!info) return { warnings, labels, cached, links };
  const find = (id: string) => info.devices.find((d) => d.device_id === id);
  const unavailable = (b?: Board) => {
    if (!b) return "未登记设备";
    const reason =
      b.state === "conflict"
        ? b.conflict_reason || "归属冲突"
        : states[b.state];
    return b.label + " · " + reason;
  };
  function describe(b: Board, l: BoardLink) {
    links.set(b.device_id, l);
    if (l.protocol_issue && !warnings.includes(l.protocol_issue))
      warnings.push(l.protocol_issue);
    const candidate =
      ["cache", "air"].includes(l.path) && l.state !== "verified";
    labels.push(
      b.label +
        " / " +
        l.node_name +
        " · " +
        (l.path === "usb" ? l.port : paths[l.path]) +
        (candidate ? "（连接时核验）" : ""),
    );
  }
  const sender = find(set.tx_device_id);
  const receivers = set.rx.map((r) => find(r.device_id));
  const bridges = receivers.flatMap((r) =>
    onlineLinks(r)
      .filter((l) => l.path === "usb")
      .map((l) => l.node_id),
  );
  const routes = onlineLinks(sender);
  const tx =
    routes.find((l) => l.path === "usb" || l.path === "ethernet") ||
    bridges
      .map((id) => routes.find((l) => l.path === "air" && l.node_id === id))
      .find(Boolean);
  if (sender && tx) describe(sender, tx);
  else
    warnings.push(
      routes.length
        ? sender!.label + " 无线发射需要同节点的 USB 接收板桥接"
        : unavailable(sender),
    );
  for (const b of receivers) {
    const available = onlineLinks(b);
    const link =
      available.find((l) => l.path === "usb") ||
      available.find(
        (l) =>
          l.path === "cache" &&
          tx &&
          tx.path !== "air" &&
          l.node_id === tx.node_id,
      );
    if (b && link) {
      if (link.path === "cache") cached.push(link);
      describe(b, link);
    } else if (tx || !available.length) {
      warnings.push(
        available.length
          ? b!.label + " 缓存回传需要同节点的有线发射板"
          : unavailable(b),
      );
    }
  }
  return { warnings, labels, cached, links };
}

// Physical cache may include additional slots for overcapture. It can
// reduce a plan's target, but never raise it above the Hub's limit.
export function cacheTarget(links: BoardLink[], limit?: number) {
  if (!links.length || limit == null) return;
  return Math.min(
    limit,
    ...links.map((l) =>
      Math.min(
        l.cache_capacity ?? limit,
        l.state === "verified" ? (l.check?.capacity ?? limit) : limit,
      ),
    ),
  );
}

export async function verifyCache(receiver: Board, info: Inventory) {
  const peers = onlineLinks(receiver).filter((l) => l.path === "cache");
  const routeFor = (sender?: Board) =>
    onlineLinks(sender).find(
      (l) =>
        ["usb", "ethernet"].includes(l.path) &&
        peers.some((p) => p.node_id === l.node_id),
    );
  const sender =
    info.devices.find((b) => b.model === "S31" && routeFor(b)) ||
    info.devices.find((b) => b.device_id !== receiver.device_id && routeFor(b));
  const route = routeFor(sender);
  if (!sender || !route)
    throw new Error("未找到同节点的有线发射板，请检查供电和接线。");
  const s = await api("sessions", {
    cache_probe: true,
    devices: {
      tx_device_id: sender.device_id,
      tx_path: route.path,
      rx: [{ device_id: receiver.device_id, path: "cache", role: "probe" }],
    },
    option: { channel: 11, mode_id: 4, period_us: 10000 },
  });
  const id = "sessions/" + s.session_id;
  // Inspect the cache without starting a Run or taking over another session.
  try {
    for (let i = 0; i < 32; i++) {
      await new Promise((r) => setTimeout(r, 350));
      const state = await api(id);
      if (state.state === "ready") return;
      if (state.state !== "configuring")
        throw new Error(
          state.fault || "无线缓存核验未通过，请检查独立供电和无线连接。",
        );
    }
    throw new Error("等待无线回应超时，请检查板卡供电。");
  } finally {
    const state = await api(id);
    if (["ready", "configuring"].includes(state.state)) {
      await api(
        id + "/stop",
        { generation: s.generation },
        "POST",
        state.version,
      );
      for (let i = 0; i < 12; i++) {
        await new Promise((r) => setTimeout(r, 250));
        if ((await api(id)).state !== "stopping") break;
      }
    }
    await reload();
  }
}
