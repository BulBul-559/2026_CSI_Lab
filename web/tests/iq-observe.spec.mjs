import { test, expect } from "@playwright/test";
test.skip(!!process.env.LAB_TEST_CODE, "仅使用隔离 Hub 的模拟观测");

const root = "/api/v1/iq/observe";
const region = (page) => page.getByRole("region", { name: "IQ 临时观测" });
function barrier() {
  let resolve;
  const wait = new Promise((r) => {
    resolve = r;
  });
  return { wait, release: () => resolve() };
}
async function visibility(page, hidden) {
  await page.evaluate((value) => {
    Object.defineProperty(document, "hidden", { configurable: true, value });
    document.dispatchEvent(new Event("visibilitychange"));
  }, hidden);
}
function preview(option, sequence) {
  return {
    verified: true,
    center_hz: option.center_hz,
    rate_hz: option.sample_rate_hz,
    sample_count: option.sample_count,
    duration_ms: 8.9728,
    order: "QI",
    waveform: {
      time_ms: [0, 4],
      i_min: [-2, -3],
      i_max: [2, 3],
      q_min: [-3, -4],
      q_max: [3, 4],
    },
    spectrum: { freq_hz: [-1e6, 1e6], dbfs: [-40, -60] },
    stft: {
      freq_hz: [-1e6, 1e6],
      time_ms: [0, 4],
      nfft: 2,
      dbfs: [
        [-45, -55],
        [-35, -60],
      ],
    },
    quality: { rms_dbfs: -20 - sequence, warnings: [] },
  };
}
async function setup(page, model = "C5", mobile = false) {
  const option = {
    device_id: "test-device",
    model,
    label: "测试接收板",
    profile: model.toLowerCase() + "-iq8-20m-179456",
    center_hz: 2462000000,
    sample_rate_hz: 20000000,
    sample_count: 179456,
  };
  const preflight = {
    ...option,
    board: model,
    application: "csi",
    order: "QI",
    order_verified: false,
  };
  const bench = {
    polls: [],
    writes: [],
    row: null,
    expires: 60000,
    errors: [],
  };
  page.on("pageerror", (e) => bench.errors.push(e.message));
  if (mobile)
    await page.route("**/api/v1/access/me", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        response,
        json: { ...(await response.json()), local: 0 },
      });
    });
  await page.route("**" + root + "**", async (route) => {
    const request = route.request();
    const url = new URL(request.url());
    const now = Date.now();
    if (request.method() === "GET") {
      const after = Number(url.searchParams.get("after")),
        picture = url.searchParams.get("picture") === "true";
      bench.polls.push({ after, picture });
      const observation = bench.row && { ...bench.row };
      if (observation && picture && observation.sequence > after)
        observation.preview = preview(option, observation.sequence);
      const json = { observation, server_ms: now, options: [option] };
      const custom = await bench.onRead?.(json);
      return route.fulfill(custom ?? { json });
    }
    const action = url.pathname.split("/").at(-1);
    bench.writes.push(action);
    const id = "temporary";
    let reply;
    if (action === "prepare") {
      bench.row = null;
      reply = {
        observation_id: id,
        preflight,
        expires_at: now + bench.expires,
      };
    } else if (action === "start") {
      expect(request.postDataJSON()).toEqual({ confirmed: true });
      bench.row = {
        observation_id: id,
        device_id: option.device_id,
        preflight,
        state: "observing",
        sequence: 1,
        started_at: now,
        completed_at: now,
        duration_s: 60,
        lease_until: now + 12000,
        deadline: now + 60000,
        gap_ms: null,
        drain_ms: 9.31,
      };
      reply = { observation_id: id, deadline: bench.row.deadline };
    } else if (action === "lease") {
      if (bench.denyLease)
        return route.fulfill({
          status: 409,
          json: { error: { message: "租约被拒" } },
        });
      bench.row.lease_until = now + 12000;
      reply = { lease_until: bench.row.lease_until };
    } else if (action === "stop") {
      bench.row.state = "stopping";
      reply = { observation_id: id };
    } else throw new Error("未声明的观测命令 " + action);
    await bench.onWrite?.(action);
    return route.fulfill({ json: reply });
  });
  await page.goto("/#observe");
  await page.getByRole("link", { name: "IQ 回放" }).click();
  const panel = region(page);
  await expect(panel).toBeVisible();
  const press = (name) =>
    panel.getByRole("button", { name, exact: true }).click();
  async function start() {
    await press("核验设备");
    await press("确认并开始观测");
    await expect(panel).toContainText("第 1 段");
  }
  return { bench, panel, press, start };
}
test("C5 暂停只冻结画面，继续显示最新段，预览跳帧与相邻段空隙分开", async ({
  page,
}) => {
  await page.setViewportSize({ width: 390, height: 844 });
  const { bench, panel, press, start } = await setup(page);
  await start();
  await expect(panel).toContainText("首段，无前段");
  await expect(panel).toContainText("8.9728 ms");
  await press("暂停画面");
  Object.assign(bench.row, {
    sequence: 4,
    gap_ms: 36.127,
    lease_until: Date.now() + 5500,
  });
  await expect(panel).toContainText("已读 4 段");
  await expect(panel).toContainText("画面已暂停");
  await expect(panel).toContainText("-21.00 dBFS");
  await expect.poll(() => bench.writes).toEqual(["prepare", "start", "lease"]);
  expect(bench.polls.at(-1)).toEqual({ after: 1, picture: false });
  await press("继续显示");
  await expect(panel).toContainText("-24.00 dBFS");
  await expect(panel).toContainText("本页未显示 2 段预览");
  await expect(panel).toContainText("距第 3 段的估算空隙 36.127 ms");
  await expect(panel).toContainText("回读耗时 9.3 ms");
  await expect(page.locator(".iqPlots canvas")).toHaveCount(3);
  await expect
    .poll(() => panel.evaluate((el) => el.scrollWidth - el.clientWidth))
    .toBeLessThanOrEqual(1);
  await press("暂停画面");
  Object.assign(bench.row, {
    state: "ended",
    recovery: "confirmed",
    sequence: 6,
    gap_ms: null,
    drain_ms: null,
  });
  await expect(panel).toContainText("已恢复原应用");
  await expect(panel).toContainText("-24.00 dBFS");
  await press("显示最后一段");
  await expect(panel).toContainText("-26.00 dBFS");
  await expect(panel).toContainText("距第 5 段的估算空隙 未知");
  await expect(panel).toContainText("回读耗时 未知");
  expect(bench.errors).toEqual([]);
});
test("S31 锁屏与离开页面不续租，启动回执迟到不能恢复控制", async ({ page }) => {
  const { bench, panel, press } = await setup(page, "S31");
  const held = barrier();
  bench.onWrite = (action) => (action === "start" ? held.wait : undefined);
  await press("核验设备");
  await press("确认并开始观测");
  await expect.poll(() => bench.writes).toEqual(["prepare", "start"]);
  await visibility(page, true);
  await page.evaluate(() => window.dispatchEvent(new Event("pagehide")));
  bench.row.lease_until = Date.now() + 6000;
  held.release();
  const hiddenCount = bench.polls.length;
  await page.evaluate(() => window.dispatchEvent(new Event("pageshow")));
  expect(bench.polls).toHaveLength(hiddenCount);
  await visibility(page, false);
  await expect(panel).toContainText("本页仅查看状态");
  await expect(panel).toContainText("S31");
  await expect(panel).toContainText("命令回执尚未确认");
  await expect.poll(() => bench.polls.length).toBeGreaterThan(hiddenCount + 1);
  expect(bench.writes).toEqual(["prepare", "start"]);
  await press("停止观测并释放");
  await expect(panel).toContainText("等待回读与释放");
  expect(bench.writes).toEqual(["prepare", "start", "stop"]);
  expect(bench.errors).toEqual([]);
});
test("慢客户端的旧预览迟到不覆盖新段，锁屏回来仅查看", async ({ page }) => {
  const { bench, panel, press, start } = await setup(page);
  await start();
  const held = barrier();
  let blocked = 0;
  bench.onRead = async () => {
    blocked++;
    await held.wait;
  };
  Object.assign(bench.row, { sequence: 5, lease_until: Date.now() + 7000 });
  await expect.poll(() => blocked).toBe(1);
  for (let i = 0; i < 2; i++) {
    await press("暂停画面");
    await press("继续显示");
  }
  expect(blocked).toBe(1);
  await visibility(page, true);
  bench.onRead = undefined;
  Object.assign(bench.row, { sequence: 8, gap_ms: 7.85 });
  await visibility(page, false);
  await expect(panel).toContainText("-28.00 dBFS");
  held.release();
  const reads = bench.polls.length;
  await expect.poll(() => bench.polls.length).toBeGreaterThan(reads);
  await expect(panel).toContainText("本页仅查看状态");
  await expect(panel).toContainText("本页未显示 6 段预览");
  await expect(panel).toContainText("-28.00 dBFS");
  expect(bench.writes).toEqual(["prepare", "start"]);
  expect(bench.errors).toEqual([]);
});
test("拒绝续租后不重试，新观测序号较小时也能读取已结束的末段", async ({
  page,
}) => {
  const { bench, panel, start } = await setup(page, "S31");
  await start();
  bench.denyLease = true;
  Object.assign(bench.row, { sequence: 8, lease_until: Date.now() + 7000 });
  await expect(panel).toContainText("租约被拒");
  const count = bench.polls.length;
  await expect.poll(() => bench.polls.length).toBeGreaterThan(count);
  expect(bench.writes).toEqual(["prepare", "start", "lease"]);
  Object.assign(bench.row, {
    state: "ended",
    observation_id: "another",
    sequence: 2,
    gap_ms: 51,
  });
  await expect(panel).toContainText("已结束");
  await expect(panel).toContainText("-22.00 dBFS");
  await expect(panel).toContainText("本页未显示 1 段预览");
  expect(bench.polls.slice(-2)).toEqual([
    { picture: true, after: 8 },
    { picture: true, after: 0 },
  ]);
  expect(bench.writes).toEqual(["prepare", "start", "lease"]);
  expect(bench.errors).toEqual([]);
});
test("预检到期与后台返回必须重新确认，断线恢复不自动续租", async ({ page }) => {
  const { bench, panel, press, start } = await setup(page);
  bench.expires = 1600;
  await press("核验设备");
  const confirm = panel.getByRole("button", { name: "确认并开始观测" });
  await expect(confirm).toBeVisible();
  await expect(panel).toContainText("确认时间已过");
  await expect(confirm).toHaveCount(0);
  bench.expires = 60000;
  await press("核验设备");
  await expect(confirm).toBeVisible();
  await visibility(page, true);
  await visibility(page, false);
  await expect(confirm).toHaveCount(0);
  await start();
  await page.evaluate(() => window.dispatchEvent(new Event("offline")));
  await expect(panel).toContainText("断开连接");
  bench.row.lease_until = Date.now() + 5000;
  await page.evaluate(() => window.dispatchEvent(new Event("online")));
  await expect(panel).toContainText("本页仅查看状态");
  await expect(panel.getByRole("alert")).toHaveCount(0);
  expect(bench.writes).toEqual(["prepare", "prepare", "prepare", "start"]);
  expect(bench.errors).toEqual([]);
});
test("慢客户端读取超时不堆积请求，恢复后不重发启动或续租", async ({ page }) => {
  const { bench, panel, start } = await setup(page);
  await start();
  const held = barrier();
  let reads = 0;
  bench.onRead = async () => {
    reads++;
    await held.wait;
  };
  await expect(panel).toContainText("读取观测状态超时", { timeout: 13000 });
  expect(reads).toBe(1);
  bench.onRead = undefined;
  Object.assign(bench.row, { sequence: 9, lease_until: Date.now() + 5500 });
  held.release();
  await expect(panel).toContainText("本页仅查看状态");
  await expect(panel).toContainText("-29.00 dBFS");
  await expect(panel.getByRole("alert")).toHaveCount(0);
  expect(bench.writes).toEqual(["prepare", "start"]);
  expect(bench.errors).toEqual([]);
});
test("刷新只恢复观测状态，Hub 重启丢失预览时不保留旧波形", async ({ page }) => {
  const { bench, panel, start } = await setup(page, "S31");
  await start();
  Object.assign(bench.row, { sequence: 5, lease_until: Date.now() + 7100 });
  await page.reload();
  await expect(panel).toContainText("本页仅查看状态");
  await expect(panel).toContainText("-25.00 dBFS");
  await expect(page.locator(".iqPlots canvas")).toHaveCount(3);
  Object.assign(bench.row, {
    state: "failed",
    error: "Hub 已重启，请重新核验设备",
    sequence: 0,
    recovery: "isolated",
  });
  await expect(panel).toContainText("Hub 已重启");
  await expect(page.locator(".iqPlots canvas")).toHaveCount(0);
  await expect(panel).not.toContainText("-25.00 dBFS");
  expect(bench.writes).toEqual(["prepare", "start"]);
  expect(bench.errors).toEqual([]);
});
test("手机不请求本机专属临时观测状态或命令", async ({ page }) => {
  const { bench, panel } = await setup(page, "S31", true);
  await expect(panel).toContainText("仅限 PC-A 本机管理入口");
  await expect(panel.getByRole("button")).toHaveCount(0);
  await visibility(page, true);
  await visibility(page, false);
  expect(bench.polls).toEqual([]);
  expect(bench.writes).toEqual([]);
});
