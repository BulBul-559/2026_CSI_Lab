import { createHash } from "node:crypto";
import { test, expect } from "@playwright/test";

test.skip(!!process.env.LAB_TEST_CODE, "仅在隔离的本机免登录环境验证");
const packet = 672;
const limit = 179456;
const hash = (data) => createHash("sha256").update(data).digest("hex");
const button = (scope, name) =>
  scope.getByRole("button", { name, exact: true });

// Gap lengths and run lengths are expressed in complete ESR2 packets. A missing
// packet occupies time, never bytes. Values depend on absolute sample position.
function spool(lengths, known = true) {
  const lines = [],
    parts = [],
    spans = [];
  let end = 0,
    stored = 0,
    gaps = 0;
  for (const [skip, packets] of lengths) {
    if (skip) {
      lines.push({
        kind: "gap",
        first_missing: end,
        end_exclusive: end + skip * packet,
      });
      gaps++;
      end += skip * packet;
    }
    if (!packets) continue;
    const count = packets * packet;
    lines.push({
      kind: "segment",
      first_sample: end,
      end_exclusive: end + count,
      first_time_us: 100 + Math.floor(end / 20),
      byte_offset: 2 * stored,
    });
    const part = Buffer.alloc(count * 2);
    for (let i = 0; i < count; i++)
      part.writeUInt16LE((end + i) % 65521, 2 * i);
    parts.push(part);
    spans.push([end, end + count]);
    end += count;
    stored += count;
  }
  const raw = Buffer.concat(parts);
  const status = {
    schema: "esr2-spool/1",
    epoch: 7,
    center_hz: 2462000000,
    rate_hz: 20000000,
    order: "QI",
    order_verified: false,
    expected_end: known ? end : null,
    start_known: spans[0]?.[0] === 0,
    end_known: known,
    complete: known && stored > 0 && !gaps,
    first_sample: spans[0]?.[0] ?? null,
    recorded_pairs: stored,
    missing_pairs: end - stored,
    longest_pairs: Math.max(0, ...spans.map(([a, b]) => b - a)),
    gaps,
    duplicates: 0,
    reordered: 0,
    late: 0,
    other_epoch: 0,
    malformed: 0,
    evidence: { simulated: true, stop_confirmed: known },
    sha256: hash(raw),
  };
  if (!stored) status.error = "没有实收数据";
  const files = [
    ["status.json", Buffer.from(JSON.stringify(status))],
    [
      "index.jsonl",
      Buffer.from(lines.map((line) => JSON.stringify(line)).join("\n")),
    ],
    ["samples.iq8", raw],
  ].map(([name, buffer]) => ({
    name,
    mimeType: "application/octet-stream",
    buffer,
  }));
  return { files, parts, spans };
}

async function open(page, source) {
  await page.goto("/#observe");
  await page.getByRole("link", { name: "IQ 回放" }).click();
  const panel = page
    .locator("details")
    .filter({ hasText: "S31 长流实验" })
    .first();
  await panel.locator("summary").first().click();
  await panel.getByLabel("数据来源").selectOption("spool");
  await load(panel, source);
  return panel;
}
async function load(panel, source) {
  await panel.getByLabel("实验文件").setInputFiles(source.files);
  await button(panel, "核验文件").click();
  await expect(panel.getByText("索引与原始流 SHA-256 已核对")).toBeVisible();
}

test("回传计数独立显示各环节，未知尾段不推算丢包", async ({ page }) => {
  const source = spool(
    [
      [0, 2],
      [1, 1],
    ],
    false,
  );
  let transport = {
    target_packets: 29761,
    submitted_packets: 7,
    received_packets: 6,
    enqueued_packets: 5,
    processed_packets: 4,
    stored_packets: 3,
    queue_peak_packets: 5,
    queue_capacity_packets: 8192,
    overflow_packets: 1,
    terminal_status: "DMA_OVERRUN",
  };
  await page.route("**/iq/esr2/replay?*", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    if (transport) {
      json.transport = transport;
      json.failed = true;
      json.stop_confirmed = transport.terminal_status !== null;
    }
    await route.fulfill({ response, json });
  });

  const panel = await open(page, source);
  const block = panel.locator("details.transport");
  const toggle = block.getByText("回传计数", { exact: true });
  await expect(block.locator("dl")).toBeHidden();
  await toggle.click();
  const count = (label) =>
    block
      .locator("dl > div")
      .filter({ has: page.getByText(label, { exact: true }) })
      .locator("dd");
  for (const [label, value] of [
    ["板端提交", "7 包"],
    ["主机实收", "6 包"],
    ["主机入队", "5 包"],
    ["主机处理", "4 包"],
    ["已保存", "3 包"],
    ["目标包数", "29,761 包"],
    ["队列峰值", "5 包"],
    ["队列容量", "8,192 包"],
    ["队列溢出", "1 包"],
    ["板端回执", "DMA_OVERRUN"],
  ])
    await expect(count(label)).toHaveText(value);
  await expect(block).toContainText("末尾未知，缺口仅统计已确认的区间");
  await expect(panel).toContainText("已知缺失 672 点");
  await expect(block).not.toContainText("29,758");
  const columns = () =>
    block
      .locator("dl")
      .evaluate(
        (el) => getComputedStyle(el).gridTemplateColumns.split(" ").length,
      );
  await expect.poll(columns).toBe(5);
  await page.setViewportSize({ width: 360, height: 760 });
  await expect.poll(columns).toBe(2);
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(360);
  await toggle.click();
  await expect(block.locator("dl")).toBeHidden();

  transport = {
    target_packets: 29761,
    submitted_packets: null,
    received_packets: null,
    enqueued_packets: null,
    processed_packets: null,
    stored_packets: 3,
    queue_peak_packets: null,
    queue_capacity_packets: null,
    overflow_packets: 0,
    terminal_status: null,
  };
  await load(panel, source);
  await toggle.click();
  await expect(block.getByText("未记录", { exact: true })).toHaveCount(7);
  await expect(count("队列溢出")).toHaveText("0 包");
  await expect(block).not.toContainText("DMA_OVERRUN");
  transport = undefined;
  await load(panel, source);
  await expect(block).toHaveCount(0);
  await expect(panel.locator(".timeline")).toBeVisible();
});

test("双端缺口与 1080 处分页，跨块定位只送出所选连续段的原字节", async ({
  page,
}) => {
  const requests = [];
  page.on("request", (req) => {
    if (req.url().includes("/iq/preview?"))
      requests.push(hash(req.postDataBuffer()));
  });
  const items = Array.from({ length: 1079 }, () => [1, 1]);
  items[1] = [1, 800];
  items.push([1, 0]);
  const source = spool(items);
  const panel = await open(page, source);
  const timeline = panel.locator(".timeline"),
    chart = timeline.locator(".current");
  await expect(chart).toContainText("从样本 2016 起的 179456 点");
  await expect(
    timeline.getByRole("img", { name: /1080 处缺口/ }),
  ).toBeVisible();
  expect(requests).toHaveLength(0);
  await timeline.locator("summary").click();
  const rows = timeline.getByRole("listitem");
  await expect(rows).toHaveCount(8);
  await expect(button(rows.first(), "前一段末尾")).toBeDisabled();
  await button(rows.nth(2), "前一段末尾").click();
  await expect(chart).toContainText(
    `从样本 ${source.spans[1][1] - limit} 起的 ${limit} 点`,
  );
  expect(requests.at(-1)).toBe(hash(source.parts[1].subarray(-2 * limit)));
  await button(rows.nth(2), "后一段开头").click();
  await expect(chart).toContainText(`从样本 ${source.spans[2][0]} 起的 672 点`);
  expect(requests.at(-1)).toBe(hash(source.parts[2]));
  await page.setViewportSize({ width: 360, height: 760 });
  await button(timeline, "下一页").click();
  await expect(rows.first()).toContainText("#9");
  await timeline.getByLabel("目标页码").fill("135");
  await button(timeline, "跳转").click();
  await expect(rows.last()).toContainText("#1080 末端");
  await expect(button(rows.last(), "后一段开头")).toBeDisabled();
  await button(rows.last(), "前一段末尾").click();
  await expect(chart).toContainText(
    `从样本 ${source.spans.at(-1)[0]} 起的 672 点`,
  );
  expect(requests.at(-1)).toBe(hash(source.parts.at(-1)));
  await button(timeline, "连续段").click();
  await expect(rows).toHaveCount(7);
  await button(rows.first(), "查看段首").click();
  await expect(chart).toContainText(
    `从样本 ${source.spans[1072][0]} 起的 672 点`,
  );
  await button(timeline, "返回最长段").click();
  await expect(chart).toContainText("从样本 2016 起的 179456 点");
  expect(requests.at(-1)).toBe(hash(source.parts[1].subarray(0, 2 * limit)));
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(360);
});

test("段内绝对位置严格按半开区间，允许最后一对、排除缺口与未知尾", async ({
  page,
}) => {
  const source = spool(
    [
      [0, 2],
      [1, 1],
    ],
    false,
  );
  const panel = await open(page, source);
  const start = panel.getByLabel("绝对样本起点");
  await expect(panel.getByText(/末尾未知，索引之后/)).toBeVisible();
  for (const value of ["1344", "2016", "1.5", "-1", "1e2"]) {
    await start.fill(value);
    await button(panel, "定位窗口").click();
    await expect(panel.getByRole("alert")).toContainText("所选连续段内的整数");
    await expect(panel.locator(".iqPlots")).toHaveCount(0);
  }
  await start.fill("1343");
  const next = page.waitForRequest(/iq\/preview\?/);
  await button(panel, "定位窗口").click();
  expect((await next).postDataBuffer()).toEqual(source.parts[0].subarray(-2));
  await expect(panel.locator(".current")).toContainText(
    "从样本 1343 起的 1 点",
  );
  await expect(panel.locator(".iqPlots canvas")).toHaveCount(3);
  await load(panel, spool([[4, 0]]));
  await expect(panel.getByText("没有实收样本", { exact: false })).toBeVisible();
  await panel.getByText("逐段查看", { exact: false }).click();
  await expect(panel.getByRole("listitem")).toContainText("[0, 2688)");
  await expect(start).toHaveCount(0);
  await load(panel, spool([], false));
  await expect(
    panel.locator(".timeline svg, .iqPlots, .timeline details"),
  ).toHaveCount(0);
});

test("切换、取消、改文件和错误响应均不能显示过期波形", async ({ page }) => {
  const source = spool([
    [1, 3],
    [1, 1],
  ]);
  const panel = await open(page, source),
    start = panel.getByLabel("绝对样本起点");
  const chart = panel.locator(".iqPlots"),
    locate = button(panel, "定位窗口");
  const stalled = [];
  await page.route("**/iq/preview?*", async (route) => {
    const body = route.request().postDataBuffer();
    if (body.readUInt16LE(0) === 675) {
      await route.fulfill({ json: { sha256: "invalid" } });
      return;
    }
    if (body.readUInt16LE(0) === 674) return route.continue();
    await new Promise((release) => stalled.push(release));
    await route
      .fulfill({ status: 409, json: { error: { message: "过期错误" } } })
      .catch(() => {});
  });
  const hold = async (number) => {
    await start.fill("673");
    await locate.click();
    await expect.poll(() => stalled.length).toBe(number);
    await expect(chart).toHaveCount(0);
  };
  await hold(1);
  await start.fill("674");
  await locate.click();
  await expect(panel.locator(".current")).toContainText("从样本 674 起的");
  stalled[0]();
  await expect(chart).toBeVisible();
  await start.fill("675");
  await locate.click();
  await expect(panel.getByRole("alert")).toContainText("与所选采样窗口不符");
  await expect(chart).toHaveCount(0);
  await hold(2);
  await button(panel, "取消预览").click();
  stalled[1]();
  await expect(panel.getByRole("alert")).toHaveCount(0);
  await hold(3);
  await load(panel, spool([[0, 1]]));
  stalled[2]();
  await expect(panel.locator(".current")).toContainText("从样本 0 起的 672 点");
  await expect(panel.getByRole("alert")).toHaveCount(0);
});

test("跨块窗口的第二块摘要不符时绝不发送预览", async ({ page }) => {
  let previews = 0;
  page.on("request", (request) => {
    if (request.url().includes("/iq/preview?")) previews++;
  });
  await page.route("**/iq/esr2/replay?*", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    expect(json.navigation.sha256_blocks).toHaveLength(2);
    json.navigation.sha256_blocks[1] = "0".repeat(64);
    await route.fulfill({ response, json });
  });
  const panel = await open(page, spool([[0, 800]]));
  await expect(panel.locator(".iqPlots")).toBeVisible();
  await panel.getByLabel("绝对样本起点").fill("400000");
  await button(panel, "定位窗口").click();
  await expect(panel.getByRole("alert")).toContainText(
    "所选数据块与已核验的长流不符",
  );
  await expect(panel.locator(".iqPlots")).toHaveCount(0);
  expect(previews).toBe(0);
});

test("离开 IQ 回放时取消窗口请求，重新进入不复用旧原件", async ({ page }) => {
  await page.addInitScript(() => {
    const fetch = window.fetch;
    window.fetch = (url, options) => {
      if (!String(url).includes("/iq/preview?")) return fetch(url, options);
      window.previewState = "reading";
      return new Promise((_, reject) =>
        options.signal.addEventListener("abort", () => {
          window.previewState = "aborted";
          reject(options.signal.reason);
        }),
      );
    };
  });
  const panel = await open(page, spool([[0, 1]]));
  await button(panel, "定位窗口").click();
  await expect
    .poll(() => page.evaluate(() => window.previewState))
    .toBe("reading");
  await page
    .locator("main")
    .getByRole("link", { name: "CSI", exact: true })
    .click();
  await expect
    .poll(() => page.evaluate(() => window.previewState))
    .toBe("aborted");
  await page.getByRole("link", { name: "IQ 回放" }).click();
  await panel.locator("summary").first().click();
  await expect(panel.locator(".timeline, .iqPlots")).toHaveCount(0);
  await expect(panel.getByLabel("实验文件")).toHaveValue("");
});

test("旧版无导航仍回看最长段，索引不符时清除旧图", async ({ page }) => {
  let legacy = true;
  await page.route("**/iq/esr2/replay?*", async (route) => {
    const res = await route.fetch();
    const json = await res.json();
    if (legacy) delete json.navigation;
    else json.navigation.end_pair++;
    await route.fulfill({ response: res, json });
  });
  const panel = await open(
    page,
    spool([
      [1, 1],
      [1, 2],
    ]),
  );
  await expect(panel.getByText(/缺口位置（前 2 处/)).toBeVisible();
  await expect(panel.locator(".iqPlots canvas")).toHaveCount(3);
  await expect(panel.getByLabel("绝对样本起点")).toHaveCount(0);
  legacy = false;
  await button(panel, "核验文件").click();
  await expect(panel.getByRole("alert")).toContainText("连续段索引与文件不符");
  await expect(panel.locator(".iqPlots")).toHaveCount(0);
});
