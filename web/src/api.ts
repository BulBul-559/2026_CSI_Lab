import { ref } from "vue";
export type XYZ = [number, number, number];
export type Operator = {
  client_id: string;
  display_name: string;
  operator_id: string;
  csrf_token: string | null;
  open_access?: boolean;
  version: number;
  local?: number;
};
export type Project = {
  project_id: string;
  name: string;
  place: string;
  owner: string;
  description: string;
  version: number;
};
export type Registration = {
  source_unit: string;
  up_axis: string;
  model_to_project: number[][];
};
export type Scene = {
  scene_version_id: string;
  revision_no: number;
  description: string;
  model_asset_id: string | null;
  registration: Registration | null;
  frame: { ground_z_m: number };
};
export type Site = {
  job_id?: string | null;
  locked?: boolean;
  location_id?: string;
  tx_site_id?: string;
  code: string;
  xyz_m: XYZ;
  reference: string;
  note?: string;
};
export const who = ref<Operator>();
export const error = ref("");
export const busy = ref(false);
// Older development Hubs shared a version with CSI-only builds.
export const hubInfo = ref<{ version: string; schema: number }>();
export const iqSupported = ref(false);
export async function detectIQSupport() {
  hubInfo.value = undefined;
  const controller = new AbortController();
  const timeout = window.setTimeout(() => controller.abort(), 3000);
  try {
    const response = await fetch("/api/v1/health", {
      cache: "no-store",
      signal: controller.signal,
    });
    const info = response.ok ? await response.json() : null;
    const schema = info?.schema;
    if (Number.isSafeInteger(schema) && typeof info?.version === "string") {
      hubInfo.value = { version: info.version, schema };
    }
    iqSupported.value = Number.isSafeInteger(schema) && schema >= 21;
  } catch {
    // An unavailable health check must not block CSI access or reset login.
    iqSupported.value = false;
  } finally {
    window.clearTimeout(timeout);
  }
}
// LAN phones may open the Hub over HTTP, where randomUUID is unavailable.
export function requestId() {
  return Array.from(crypto.getRandomValues(new Uint8Array(16)), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}
export async function action(fn: () => Promise<void>) {
  if (busy.value) return;
  busy.value = true;
  error.value = "";
  try {
    await fn();
  } catch (e) {
    error.value = (e as Error).message;
  } finally {
    busy.value = false;
  }
}
export async function api<T = any>(
  path: string,
  data?: unknown,
  method = data === undefined ? "GET" : "POST",
  version?: number,
  signal?: AbortSignal,
): Promise<T> {
  if (
    !iqSupported.value &&
    /^(?:iq\/|mode-operations(?:\/|$)|devices\/[^/]+\/(?:probe-bridge|capabilities)$)/.test(
      path,
    )
  )
    throw Error("当前 Hub 未确认支持 IQ，请刷新页面重新检查。");
  const headers: Record<string, string> = {};
  if (data !== undefined) {
    if (!(data instanceof FormData))
      headers["content-type"] = "application/json";
    if (who.value) {
      if (who.value.csrf_token) headers["X-CSRF-Token"] = who.value.csrf_token;
      headers["X-Operator-ID"] = who.value.operator_id;
    }
    headers["Idempotency-Key"] = requestId();
    if (version !== undefined) headers["If-Match"] = '"' + version + '"';
  }
  const response = await fetch("/api/v1/" + path, {
    headers,
    method,
    signal,
    body: data instanceof FormData ? data : JSON.stringify(data),
  });
  const result = await response.json();
  if (!response.ok) {
    if (response.status === 401) who.value = undefined;
    const details = result.error?.details;
    throw new Error(
      (result.error?.message || "请求失败") +
        (details?.row ? " · 第 " + details.row + " 行" : "") +
        (details?.fields?.length ? " · " + details.fields.join(", ") : ""),
    );
  }
  return result;
}
export async function allPages<T>(path: string) {
  return (await collectPages<T>(path)).items;
}
export async function allSites(path: string) {
  return collectPages<Site>(path);
}
async function collectPages<T>(path: string) {
  const items: T[] = [];
  let cursor = "";
  let layout_hash = "";
  do {
    const result = await api(
      path +
        (path.includes("?") ? "&" : "?") +
        "limit=200" +
        (cursor ? "&cursor=" + encodeURIComponent(cursor) : ""),
    );
    items.push(...result.items);
    if (!cursor) layout_hash = result.layout_hash ?? "";
    cursor = result.next_cursor;
  } while (cursor);
  return { items, layout_hash };
}

export function backFromField(fallback = "") {
  const origin = sessionStorage.getItem("field-origin");
  sessionStorage.removeItem("field-origin");
  if (origin) {
    try {
      const { to, from } = JSON.parse(origin);
      if (
        to === location.hash &&
        /^(?:#(?:overview|(?:coverage|station)\/[\da-f-]{36}))?$/.test(from)
      ) {
        location.hash = from;
        return;
      }
    } catch {
      /* Obsolete session. */
    }
  }
  location.hash = fallback;
}
