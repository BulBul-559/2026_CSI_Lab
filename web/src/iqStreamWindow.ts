import type { IQResult } from "./IQPlots.vue";

export type StreamNavigation = {
  spans: [number, number][];
  end_pair: number;
  block_bytes: number;
  sha256_blocks: string[];
};

const maxPairs = 179456;
const blockBytes = 1024 * 1024;

async function digest(data: ArrayBuffer) {
  const hash = await crypto.subtle.digest("SHA-256", data);
  return Array.from(new Uint8Array(hash), (n) =>
    n.toString(16).padStart(2, "0"),
  ).join("");
}

// The file holds only received pairs. Bytes following a gap start at the
// next compact file offset, not at the same offset as the sampling clock.
function windowRange(size: number, nav: StreamNavigation, start: number) {
  if (
    !Number.isSafeInteger(start) ||
    start < 0 ||
    !Number.isSafeInteger(nav.end_pair) ||
    start >= nav.end_pair ||
    nav.block_bytes !== blockBytes ||
    nav.sha256_blocks.length !== Math.ceil(size / blockBytes)
  )
    throw Error("采样位置或长流文件索引无效。");

  let stored = 0,
    last = -1,
    offset = -1,
    bytes = 0;
  for (const [first, end] of nav.spans) {
    if (
      !Number.isSafeInteger(first) ||
      !Number.isSafeInteger(end) ||
      first <= last ||
      end <= first ||
      end > nav.end_pair
    )
      throw Error("长流连续段范围无效。");
    if (first <= start && start < end) {
      offset = 2 * (stored + start - first);
      bytes = 2 * Math.min(maxPairs, end - start);
    }
    stored += end - first;
    last = end;
  }
  if (stored * 2 !== size) throw Error("长流文件长度已改变，请重新核验。");
  if (offset < 0) throw Error("该位置在缺口内，请选择连续段中的采样点。");
  return { offset, bytes };
}

export async function previewStreamWindow(
  raw: File,
  nav: StreamNavigation,
  order: "IQ" | "QI",
  start: number,
  signal: AbortSignal,
): Promise<IQResult> {
  signal.throwIfAborted();
  if (!crypto.subtle) throw Error("核对数据块需要本机或 HTTPS 页面。");
  const { offset, bytes } = windowRange(raw.size, nav, start);
  const first = Math.floor(offset / blockBytes);
  const last = Math.floor((offset + bytes - 1) / blockBytes);
  const selected = new Uint8Array(bytes);
  // At most two blocks, even for multi-gigabyte recordings. Send the same
  // verified bytes we read here, never a second slice from a potentially changed file.
  for (let i = first; i <= last; i++) {
    const base = i * blockBytes;
    const data = await raw.slice(base, base + blockBytes).arrayBuffer();
    if ((await digest(data)) !== nav.sha256_blocks[i])
      throw Error("所选数据块与已核验的长流不符，请重新选择文件。");
    signal.throwIfAborted();
    const begin = Math.max(offset, base);
    const end = Math.min(base + data.byteLength, offset + bytes);
    selected.set(
      new Uint8Array(data, begin - base, end - begin),
      begin - offset,
    );
  }
  const sha256 = await digest(selected.buffer);
  signal.throwIfAborted();
  const params = new URLSearchParams({
    order,
    center_hz: "2462000000",
    rate_hz: "20000000",
  });
  const response = await fetch("/api/v1/iq/preview?" + params, {
    method: "POST",
    headers: { "Content-Type": "application/octet-stream" },
    body: selected,
    signal,
  });
  const data = await response.json();
  signal.throwIfAborted();
  if (!response.ok) throw Error(data.error?.message || "所选窗口读取失败");
  if (
    data.sha256 !== sha256 ||
    data.order !== order ||
    data.sample_count !== bytes / 2 ||
    data.rate_hz !== 20000000 ||
    data.center_hz !== 2462000000
  )
    throw Error("返回的波形与所选采样窗口不符。");
  return data;
}
