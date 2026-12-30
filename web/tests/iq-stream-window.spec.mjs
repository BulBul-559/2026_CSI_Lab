import { test, expect } from "@playwright/test";
import { createHash } from "node:crypto";
import { File } from "node:buffer";
import { previewStreamWindow } from "../src/iqStreamWindow.ts";

const sha = (bytes) => createHash("sha256").update(bytes).digest("hex");
const block = 1 << 20;
const first = 3;
const second = 800;
const length = 672 * 300;
const end = second + length;
const data = Buffer.concat([
  Buffer.alloc(block, 5),
  Buffer.alloc(2 * (672 + length) - block / 4, 9),
]);
// The second span is in a compact file after another 672-pair span.
// Keep a long third span so the second file block is a short tail.
const last = end + 91;
const done = last + data.length / 2 - 672 - length;
const file = new File([data], "samples.iq8");
const nav = {
  spans: [
    [first, first + 672],
    [second, end],
    [last, done],
  ],
  end_pair: done + 37,
  block_bytes: block,
  sha256_blocks: [sha(data.subarray(0, block)), sha(data.subarray(block))],
};
const original = globalThis.fetch;
let requests;
test.beforeEach(() => {
  requests = [];
  globalThis.fetch = async (path, { body }) => {
    requests.push(body);
    const order = new URL(path, "http://localhost").searchParams.get("order");
    return {
      ok: true,
      json: async () => ({
        order,
        rate_hz: 20000000,
        center_hz: 2462000000,
        sample_count: body.length / 2,
        sha256: sha(body),
      }),
    };
  };
});
test.afterEach(() => {
  globalThis.fetch = original;
});
const view = (
  start,
  raw = file,
  index = nav,
  signal = new AbortController().signal,
) => previewStreamWindow(raw, index, "QI", start, signal);

test("ESR2 跳过此前所有缺口，在下一处缺口和文件末端截断", async () => {
  expect((await view(second)).sample_count).toBe(179456);
  expect((await view(end - 1)).sample_count).toBe(1);
  expect((await view(done - 3)).sample_count).toBe(3);
  expect(sha(requests[0])).toBe(sha(data.subarray(1344, 1344 + 358912)));
  expect(sha(requests[2])).toBe(sha(data.subarray(-6)));
});
test("ESR2 跨块起点使用压紧后的偏移，两个块都经复核", async () => {
  const start = last + block / 2 - length - 672 - 4;
  const expected = data.subarray(block - 8, block - 8 + 358912);
  const result = await view(start);
  expect(result.sha256).toBe(sha(expected));
  for (const byte of [0, block + 1]) {
    const changed = Buffer.from(data);
    changed[byte] ^= 1;
    await expect(
      view(start, new File([changed], "samples.iq8")),
    ).rejects.toThrow(/重新选择/);
  }
  expect(requests).toHaveLength(1);
});
test("ESR2 对缺口、长度变更、无序索引和已撤销选择不发请求", async () => {
  for (const pos of [0, first + 672, end, done, nav.end_pair, -1, first + 0.5])
    await expect(view(pos)).rejects.toThrow();
  await expect(
    view(first, new File([data.subarray(0, -2)], "short.iq8")),
  ).rejects.toThrow(/长度/);
  await expect(
    view(first, file, { ...nav, spans: nav.spans.slice().reverse() }),
  ).rejects.toThrow(/范围/);
  const cancel = new AbortController();
  cancel.abort();
  await expect(view(first, file, nav, cancel.signal)).rejects.toThrow();
  expect(requests).toHaveLength(0);
});
test("ESR2 错误窗口摘要不能成为当前波形", async () => {
  const send = globalThis.fetch;
  globalThis.fetch = async (...args) => {
    const row = await (await send(...args)).json();
    return { ok: true, json: async () => ({ ...row, sha256: "a".repeat(64) }) };
  };
  await expect(view(second)).rejects.toThrow(/不符/);
});
