import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { publish } from "./field-fixture.mjs";

test("选采待审跨端推送到总览和覆盖页并定位准确站次", async ({
  page,
  browser,
  baseURL,
}, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  const { stops, name, jobId } = await publish(page, 2, false, 0, [], {
    required: false,
  });
  const station = "/#station/" + stops[1].station_id;
  const observer = await browser.newPage({
    baseURL,
    viewport: { width: 320, height: 760 },
  });
  const actions = [];
  observer.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/(claim|lease|stop|start|runs|cancel|reviews)$/.test(r.url())
    )
      actions.push(r.url());
  });
  const pending = observer.getByLabel("待复核记录");
  const button = (name) => page.getByRole("button", { name, exact: true });
  await observer.goto("/#overview");
  const job = observer.locator(".job").filter({ hasText: name });
  await expect(job).toContainText("无必采项");
  await expect(pending).toHaveCount(0);
  await page.goto(station);
  await button("连接任务设备").click();
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  await button("开始录制").click();
  await expect(button("整组通过")).toBeVisible({ timeout: 20000 });
  await expect(pending).toContainText("全系统待复核 1 组", { timeout: 9000 });
  await expect(pending).toContainText(name);
  await expect(pending).toContainText("第 2 站 · 选采");
  await expect(job).toContainText("待审 1");
  expect(
    await observer.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await observer.screenshot({ path: info.outputPath("optional-review.png") });
  await pending.getByRole("button", { name: "前往复核" }).click();
  await expect(observer).toHaveURL(baseURL + station);
  await expect(
    observer.getByRole("button", { name: "整组通过" }),
  ).toBeEnabled();
  await expect(observer.getByRole("button", { name: "停止会话" })).toHaveCount(
    0,
  );
  await observer.goto("/#coverage/" + jobId);
  await expect(pending).toContainText("本 Job 待复核 1 组");
  await expect(pending).toContainText("第 2 站 · 选采");
  expect(
    await observer.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await button("整组通过").click();
  await expect(pending).toHaveCount(0, { timeout: 9000 });
  await button("停止会话").click();
  expect(actions).toEqual([]);
  await observer.close();
});

test("普通任务显式换端，观察者不续期，录制中只能查看进度", async ({
  page,
  browser,
  baseURL,
}) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  const { stops } = await publish(page, 1, false, 6000);
  const path = "/#station/" + stops[0].station_id;
  const phone = await browser.newPage({
    baseURL,
    viewport: { width: 390, height: 844 },
  });
  const button = (p, name) => p.getByRole("button", { name, exact: true });
  const arrival = (p) => p.getByRole("button", { name: "现场环境已就绪" });
  const mutations = [];
  phone.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/(claim|lease|stop|runs|cancel)$/.test(r.url())
    )
      mutations.push(r.url().split("/").at(-1));
  });
  await page.goto(path);
  await button(page, "连接任务设备").click();
  await arrival(page).click();
  await phone.goto(path);
  await expect(button(phone, "在本机接手")).toBeEnabled();
  await expect(button(phone, "停止会话")).toHaveCount(0);
  await expect(arrival(phone)).toHaveCount(0);
  expect(mutations).toEqual([]);
  await button(phone, "在本机接手").click();
  await expect(arrival(phone)).toBeVisible();
  await expect(arrival(phone)).toHaveAttribute("aria-pressed", "false");
  await expect(button(phone, "开始录制")).toBeDisabled();
  await expect(button(page, "在本机接手")).toBeVisible();
  await expect(arrival(page)).toHaveCount(0);
  await arrival(phone).click();
  await button(phone, "开始录制").click();
  await expect(page.getByLabel("录制状态")).toBeVisible();
  await expect(page.getByText(/其他终端正在采集/)).toBeVisible();
  await expect(button(page, "在本机接手")).toHaveCount(0);
  await expect(page.getByText("取消本次", { exact: true })).toHaveCount(0);
  await expect(button(phone, "整组通过")).toBeEnabled({ timeout: 25000 });
  await button(phone, "整组通过").click();
  await expect(button(phone, "整组通过")).toHaveCount(0);
  await button(page, "在本机接手").click();
  await expect(arrival(page)).toBeVisible();
  await expect(arrival(page)).toHaveAttribute("aria-pressed", "false");
  await button(page, "停止会话").click();
  expect(mutations.filter((x) => x !== "lease")).toEqual(["claim", "runs"]);
  await phone.close();
});

test("轮询间离线和操作人交接均不能沿用前一次到位确认", async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  const { stops, send, queue } = await publish(page, 1);
  const next = "接班-" + randomUUID().slice(0, 8);
  await send("operators", { display_name: next });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const person = page.locator("button.person");
  const switchTo = async (name) => {
    let release;
    const gate = new Promise((resolve) => {
      release = resolve;
    });
    await page.route(
      "**/api/v1/access/peers",
      async (route) => {
        await gate;
        await route.continue();
      },
      { times: 1 },
    );
    await person.click();
    const picker = page.getByLabel("当前身份");
    try {
      await expect(picker).toBeDisabled();
    } finally {
      release();
    }
    await picker.selectOption({ label: name });
    await expect(person).toHaveText(name);
    await expect(picker.locator("option:checked")).toHaveText(name);
    await page.locator(".dialog .row").first().getByRole("button").click();
  };
  const interrupt = () =>
    page.evaluate(() => {
      window.dispatchEvent(new Event("offline"));
      window.dispatchEvent(new Event("online"));
    });
  const starts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/(runs|start)$/.test(r.url()))
      starts.push(r.url());
  });
  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#station/" + stops[0].station_id);
  await button("简洁").click();
  const first = (await person.innerText()).trim();
  await button("连接任务设备").click();
  await page.getByText("实测位置与备注", { exact: true }).click();
  await expect(page.locator(".stationMap .mapNav .camera")).toBeVisible();
  await expect(page.locator(".stationMap .viewport .tools")).toHaveCount(0);
  await expect(page.locator(".stationMap .pinLinks .next")).toHaveCount(0);
  const position = page.getByLabel("B 实测位置");
  await position.fill("1.25 1 1");
  const arrived = page.getByRole("button", { name: "现场环境已就绪" });
  await arrived.click();
  await expect(button("开始录制")).toBeEnabled();
  await arrived.click();
  await expect(button("开始录制")).toBeDisabled();
  await arrived.click();
  await interrupt();
  await expect(arrived).toHaveAttribute("aria-pressed", "false");
  await expect(position).toHaveValue("1.25 1 1");
  await arrived.click();
  await switchTo(next);
  await expect(arrived).toHaveAttribute("aria-pressed", "false");
  await expect(position).toHaveValue("");
  await expect(button("开始录制")).toBeDisabled();
  await button("停止会话").click();
  await expect(page.locator(".stationPanel")).toContainText("设备已停发");

  const { queue_id } = await queue();
  await page.goto("/#queue/" + queue_id);
  await page.locator(".placements summary").click();
  const measured = page.getByLabel("填写实测位置").last();
  await measured.check();
  await page.getByLabel("B X", { exact: true }).fill("1.25");
  const inspect = button("核验本站设备");
  const checked = page.getByRole("button", { name: "现场环境已就绪" });
  await inspect.click();
  await checked.click();
  await interrupt();
  await expect(checked).toHaveAttribute("aria-pressed", "false");
  await expect(measured).toBeChecked();
  await inspect.click();
  await checked.click();
  await switchTo(first);
  await expect(checked).toHaveAttribute("aria-pressed", "false");
  await expect(measured).not.toBeChecked();
  await expect(inspect).toBeEnabled();
  await inspect.click();
  await expect(button("确认并开始本站")).toBeDisabled();
  expect(starts).toEqual([]);
});

test("跨配置移动同时标出反向位移、原地转向与纯升降", async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  const { stops, tasks, queue } = await publish(page, 2, true, 0, [
    { forward: [1, 0, 0] },
    { forward: [0, -1, 0] },
  ]);
  const other = await page.request.get(
    "/api/v1/plans/" + tasks[1].plan_version_id + "/stations",
  );
  const second = (await other.json()).items[1];
  const { queue_id } = await queue({
    order: "task",
    station_ids: [stops[0].station_id, second.station_id],
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const starts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().endsWith("/start"))
      starts.push(r.url());
  });
  await page.setViewportSize({ width: 320, height: 760 });
  await page.goto("/#queue/" + queue_id);
  await button("简洁").click();
  const guide = page.getByLabel("移动指引");
  const map = page.locator(".stationMap");
  await expect(map.locator("canvas")).toBeVisible();
  await expect(
    map.locator(".mapNav").getByRole("button", { name: "俯视" }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(guide.locator("svg")).toHaveCount(0);
  await button("专业").click();
  await expect(map.locator("canvas")).toBeVisible();
  await button("简洁").click();
  await button("现场设置").click();
  await button("仅文字").click();
  await expect(map).toBeHidden();
  await expect(guide).toBeVisible();
  await button("地图与文字").click();
  await button("现场设置").click();
  await expect(map.locator("canvas")).toBeVisible();
  await expect(map.locator(".pinLinks .next").first()).toBeVisible();
  const card = (device) => guide.locator(".target").filter({ hasText: device });
  await expect(card("UE A")).toContainText("目标朝向 forward (1, 0, 0)");
  await expect(page.locator(".configuration")).toContainText("CH 11");
  await button("现场设置").click();
  await page.getByLabel("通过后切站").check();
  await button("现场设置").click();
  await page.locator(".placements summary").click();
  await page.getByLabel("填写实测位置").first().check();
  await page.getByLabel("tx Z", { exact: true }).fill("1.40");
  await page.getByLabel("填写实测位置").last().check();
  await page.getByLabel("B X", { exact: true }).fill("2");
  await page.getByLabel("B Y", { exact: true }).fill("3");
  await button("核验本站设备").click();
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  await button("确认并开始本站").click();
  await expect(button("整组通过")).toBeEnabled({ timeout: 25000 });
  await button("整组通过").click();
  await expect(page.locator(".configuration")).toContainText("CH 6");
  await expect(map.locator(".pinLinks .previous").first()).toBeVisible();
  await expect(button("现场环境已就绪")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  await expect(guide.locator(".moving")).toHaveCount(3);
  await expect(card("BS")).toContainText("上站实测 T01");
  await expect(card("BS")).toContainText("降低 0.40 m");
  await expect(card("UE A")).toContainText("原地调整朝向");
  await expect(card("UE A")).toContainText("上站朝向 forward (1, 0, 0)");
  await expect(card("UE A")).toContainText("目标朝向 forward (0, -1, 0)");
  await expect(card("UE B")).toContainText("向南 1.00 m · 向西 1.00 m");
  await expect(card("UE B")).toContainText("请核对朝向");
  await expect(card("UE B")).toContainText("目标 1 / 2 / 1");
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(320);
  await button("核验本站设备").click();
  await expect(button("确认并开始本站")).toBeDisabled();
  await page.reload();
  await expect(guide).toContainText("按计划摆位");
  await expect(guide).not.toContainText("上站");
  await expect(card("UE A")).toContainText("目标朝向 forward (0, -1, 0)");
  expect(starts).toHaveLength(1);
});

test("弱网、后台与实测位置变化撤销未提交的到位确认", async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  const { stops, queue } = await publish(page, 1);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const starts = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/(runs|start)$/.test(r.url()))
      starts.push(r.url());
  });
  const background = () =>
    page.evaluate(() => {
      Object.defineProperty(document, "hidden", {
        configurable: true,
        value: true,
      });
      document.dispatchEvent(new Event("visibilitychange"));
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
  const lateReply = (pattern) =>
    page.route(
      pattern,
      async (route) => {
        const response = await route.fetch();
        await background();
        await route.fulfill({ response });
      },
      { times: 1 },
    );

  await page.setViewportSize({ width: 390, height: 844 });
  await page.goto("/#station/" + stops[0].station_id);
  await button("连接任务设备").click();
  const arrival = page.getByRole("button", { name: "现场环境已就绪" });
  await arrival.click();
  await page.route("**/api/v1/snapshot", (r) => r.abort(), { times: 1 });
  await expect(page.locator(".deviceNotice")).toContainText("Hub 连接中断");
  await expect(arrival).toBeVisible();
  await expect(arrival).toHaveAttribute("aria-pressed", "false");
  await arrival.click();
  await lateReply("**/stations/*/preflight");
  await button("开始录制").click();
  await expect(arrival).toBeEnabled();
  await expect(arrival).toHaveAttribute("aria-pressed", "false");
  await expect(button("开始录制")).toBeDisabled();
  await arrival.click();
  await button("停止会话").click();
  await expect(page.locator(".stationPanel")).toContainText("设备已停发");
  await button("连接任务设备").click();
  await expect(arrival).toBeVisible();
  await expect(arrival).toHaveAttribute("aria-pressed", "false");
  await button("停止会话").click();
  await expect(page.locator(".stationPanel")).toContainText("设备已停发");

  const { queue_id } = await queue();
  await page.goto("/#queue/" + queue_id);
  const inspect = button("核验本站设备");
  const confirmed = page.getByRole("button", { name: "现场环境已就绪" });
  await lateReply("**/queues/*/inspect");
  await inspect.click();
  await expect(inspect).toBeEnabled();
  await expect(confirmed).toHaveAttribute("aria-pressed", "false");
  await inspect.click();
  await confirmed.click();
  await page.getByLabel("填写实测位置").last().check();
  await expect(confirmed).toHaveAttribute("aria-pressed", "false");
  await confirmed.click();
  await page.getByLabel("B X", { exact: true }).fill("1.25");
  await expect(confirmed).toHaveAttribute("aria-pressed", "false");
  await confirmed.click();
  await page.route("**/queues/*/status", (r) => r.abort(), { times: 1 });
  await expect(page.locator(".console [role=alert]")).toContainText(
    "状态更新中断",
  );
  await expect(inspect).toBeEnabled({ timeout: 8000 });
  await expect(confirmed).toHaveAttribute("aria-pressed", "false");
  await expect(page.getByLabel("B X", { exact: true })).toHaveValue("1.25");
  await inspect.click();
  await expect(button("确认并开始本站")).toBeDisabled();
  await confirmed.click();
  await background();
  await expect(button("确认并开始本站")).toBeDisabled();
  expect(starts).toEqual([]);
});

test("手机集中复核区分全组并集和正式配对窗口的缺号", async ({ page }, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  await page.setViewportSize({ width: 390, height: 844 });
  const { queue } = await publish(page, 1, false, 0);
  const { queue_id } = await queue({ review: "visit" });
  // Reproduce the desk trial where B saw every sequence and A missed 72.
  await page.route("**/api/v1/packages/*/quality", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    json.sequence_gaps = 0;
    json.window_continuity = {
      selected: 100,
      first_seq: 5,
      last_seq: 176,
      missing: 72,
      jumps: 37,
      missing_only: { A: 72, B: 0 },
      missing_all: 0,
      max_gap_us: 70001,
    };
    await route.fulfill({ response, json });
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.goto("/#queue/" + queue_id);
  await button("核验本站设备").click();
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  await button("确认并开始本站").click();
  const line = page.locator(".details .continuity");
  await expect(line).toContainText("缺 72 个序号", { timeout: 25000 });
  await expect(line).toContainText("仅 A 缺 72");
  await expect(line).toContainText("仅 B 缺 0");
  await expect(line).toContainText("70.001 ms");
  await expect(page.getByLabel("勾选通过")).not.toBeChecked();
  await expect(button("勾选合格组（0）")).toBeDisabled();
  await line.screenshot({ path: info.outputPath("continuity.png") });
  await button("查看 Package").click();
  await button("查看报告").click();
  await expect(page.getByText(/全组有效序号并集缺口 0/)).toBeVisible();
  await expect(page.getByText("序号 5 → 176")).toBeVisible();
  await expect(page.getByLabel("勾选通过")).not.toBeChecked();
  await page.getByLabel("勾选通过").check();
  await page.getByRole("button", { name: /通过已选 1 组/ }).click();
  await expect(page.getByText("1 / 1 组通过")).toBeVisible();
});

test("队列执行权失效时提示先复核后补采，不自动重启", async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  await page.setViewportSize({ width: 390, height: 844 });
  const { queue } = await publish(page, 1);
  const { queue_id } = await queue();
  const root = "/api/v1/queues/" + queue_id;
  const q = await (await page.request.get(root)).json();
  Object.assign(q, { state: "faulted", fault: "QUEUE_CHANGED", pending: 5 });
  Object.assign(q.visits[0].lines[0], {
    state: "failed",
    failure: "QUEUE_CHANGED",
    attempts: 1,
  });
  const calls = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/(start|reviews|lease)$/.test(r.url()))
      calls.push(r.url());
  });
  await page.route("**" + root, (route) => route.fulfill({ json: q }));
  await page.goto("/#queue/" + queue_id);
  await expect(page.getByText(/请先复核待审的 5 组/)).toBeVisible();
  await expect(page.getByText("执行中断，请重新核验并补采本组")).toBeVisible();
  await expect(page.getByText("QUEUE_CHANGED")).toHaveCount(0);
  await expect(page.getByRole("button", { name: "核验本站设备" })).toHaveCount(
    0,
  );
  expect(calls).toEqual([]);
});

test("弱网恢复后自动重取同一版本的待复核详情", async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(50000);
  const { queue } = await publish(page, 1);
  const { queue_id } = await queue();
  const root = "/api/v1/queues/" + queue_id;
  const state = async () => (await page.request.get(root)).json();
  const button = (name) => page.getByRole("button", { name, exact: true });
  const calls = [],
    reads = [];
  let failing = true;
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/(start|reviews|runs)$/.test(r.url()))
      calls.push(r.url().split("/").at(-1));
  });
  await page.route("**/api/v1/packages/*/quality", (r) => {
    reads.push(r.request().url());
    return failing ? r.abort() : r.continue();
  });
  await page.goto("/#queue/" + queue_id);
  await button("核验本站设备").click();
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  await button("确认并开始本站").click();
  const warning = page.getByText(/待复核详情读取失败/);
  await expect(warning).toBeVisible({ timeout: 25000 });
  const before = await state();
  expect(before.state).toBe("review");
  await expect.poll(() => reads.length).toBeGreaterThan(1);
  await expect(button("整组通过")).toHaveCount(0);
  failing = false;
  await expect(button("整组通过")).toBeEnabled({ timeout: 10000 });
  await expect(warning).toHaveCount(0);
  await expect(page.getByPlaceholder("B 路判断依据")).toHaveValue(/P05/);
  const after = await state();
  expect(after.version).toBe(before.version);
  const line = after.visits[0].lines[0];
  expect(line.attempts).toBe(1);
  expect(new Set(reads).size).toBe(1);
  expect(reads[0]).toContain("/packages/" + line.package_id + "/quality");
  expect(calls).toEqual(["start"]);
  await button("整组通过").click();
  await expect(page.getByText("队列已完成")).toBeVisible();
  expect(calls).toEqual(["start", "reviews"]);
});

test("第二端只读查看联合队列和试发，不代续期或接管复核", async ({
  page,
  browser,
  baseURL,
}) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  const { stops, queue } = await publish(page, 1, false, 6000);
  const { queue_id } = await queue();
  // A second terminal has its own client cookie and its own local preferences.
  const observer = await browser.newPage({ baseURL });
  const control = [];
  observer.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/(lease|stop|start|runs|cancel|reviews)$/.test(r.url())
    )
      control.push(r.url());
  });
  await observer.goto("/#station/" + stops[0].station_id);
  await expect(
    observer.getByRole("button", { name: "连接任务设备" }),
  ).toBeVisible();
  const clientId = async (p) =>
    (await (await p.request.get("/api/v1/access/me")).json()).client_id;
  const ownerId = await clientId(page);
  const observerId = await clientId(observer);
  expect(ownerId).toBeTruthy();
  expect(observerId).toBeTruthy();
  expect(observerId).not.toBe(ownerId);
  await page.bringToFront();
  await page.goto("/#queue/" + queue_id);
  const button = (name) => page.getByRole("button", { name, exact: true });
  await button("核验本站设备").click();
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  const started = page.waitForResponse(
    "**/api/v1/queues/" + queue_id + "/start",
  );
  await button("确认并开始本站").click();
  expect((await started).status()).toBe(202);
  await observer.bringToFront();
  await expect(
    observer.getByRole("link", { name: /查看队列进度/ }),
  ).toHaveAttribute("href", "#queue/" + queue_id, { timeout: 10000 });
  await expect(observer.getByLabel("录制状态")).toBeVisible();
  await expect(observer.getByText("取消本次")).toHaveCount(0);
  await expect(observer.getByRole("button", { name: "停止会话" })).toHaveCount(
    0,
  );
  await expect(button("整组通过")).toBeEnabled({ timeout: 25000 });
  await expect(
    observer.getByRole("link", { name: /前往队列复核/ }),
  ).toHaveAttribute("href", "#queue/" + queue_id);
  await expect(
    observer.getByRole("button", { name: "整组通过" }),
  ).toBeDisabled();
  await page.bringToFront();
  await button("整组通过").click();
  await expect(page.getByText("队列已完成")).toBeVisible();

  // Keep the transient trial state visible across two observation polls.
  const session = {
    session_id: randomUUID(),
    device_check_id: randomUUID(),
    queue_id: null,
    state: "ready",
    generation: 1,
    version: 1,
  };
  await observer.route("**/api/v1/snapshot", async (r) => {
    const data = await (await r.fetch()).json();
    await r.fulfill({ json: { ...data, session } });
  });
  await observer.route("**/api/v1/sessions/" + session.session_id, (r) =>
    r.fulfill({ json: { ...session, devices: {}, config: {} } }),
  );
  await observer.bringToFront();
  await observer.goto("/#observe");
  await expect(observer.getByText(/正在试发自检/)).toBeVisible();
  await observer.waitForResponse("**/api/v1/snapshot");
  await expect(observer.getByRole("button", { name: "停止会话" })).toHaveCount(
    0,
  );
  await expect(observer.getByText(/Hub 连接中断/)).toHaveCount(0);
  expect(control).toEqual([]);
  await observer.close();
});

test("现场切站复用三维地图，录制进度、CSI 与整组审核按阶段切换", async ({
  page,
}, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "Uses the disposable open-access Hub");
  test.setTimeout(120000);
  const errors = [];
  const fullMaps = [];
  const events = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (r.url().endsWith("/map")) fullMaps.push(r.url());
    if (
      r.method() === "POST" &&
      /\/(sessions|runs|reviews|stop|cancel|claim)$/.test(r.url())
    )
      events.push(r.url().split("/").at(-1));
  });
  const { stops } = await publish(page);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const map = page.locator(".stationMap");
  const canvas = map.locator(".viewport[aria-busy=false] canvas");
  const narrow = async (width) => {
    await page.setViewportSize({ width, height: 844 });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(width);
  };
  await page.goto("/#station/" + stops[0].station_id);
  await expect(canvas).toBeVisible();
  await button("现场设置").click();
  await page.getByLabel("通过后切站").uncheck();
  await button("现场设置").click();
  await button("俯视").click();
  await map.getByLabel("移动路线").check();
  await page.getByText("实测位置与备注", { exact: true }).click();
  await page.getByLabel("B 实测位置").fill("2 3 1");
  await expect(
    map.locator(".mapLabel").filter({ hasText: "B · 实测" }),
  ).toBeVisible();
  await canvas.evaluate((el) => {
    el.dataset.proof = "original";
  });
  await button("下一站").click();
  await expect(page.getByText("第 2 站", { exact: true })).toBeVisible();
  await expect(
    map.locator(".mapLabel").filter({ hasText: "B · R02" }),
  ).toBeVisible();
  await expect(
    map.locator(".mapLabel").filter({ hasText: "实测" }),
  ).toHaveCount(0);
  await expect(canvas).toHaveAttribute("data-proof", "original");
  await expect(button("俯视")).toHaveClass(/on/);
  await expect(map.locator(".pinLinks .previous").first()).toBeVisible();
  await expect(map.locator(".pinLinks .next").first()).toBeVisible();
  await expect(map.getByLabel("移动路线")).toBeChecked();
  await page.screenshot({ path: info.outputPath("position.png") });
  await narrow(390);
  await expect(button("连接任务设备")).toBeInViewport();
  await page.screenshot({ path: info.outputPath("phone-position.png") });
  await button("上一站").click();
  await expect(page.getByText("第 1 站", { exact: true })).toBeVisible();
  await button("连接任务设备").click();
  const arrived = page.getByRole("button", { name: "现场环境已就绪" });
  await arrived.click();
  await button("下一站").click();
  await expect(page.getByText("第 2 站", { exact: true })).toBeVisible();
  await expect(arrived).toHaveAttribute("aria-pressed", "false");
  await button("简洁").click();
  await expect(
    map.locator(".mapNav").getByRole("button", { name: "俯视" }),
  ).toHaveAttribute("aria-pressed", "true");
  await expect(map.locator("canvas")).toBeVisible();
  await arrived.click();
  await expect(arrived).toHaveAttribute("aria-pressed", "true");
  await page.evaluate(() => window.scrollTo(0, 0));
  await expect(button("开始录制")).toBeInViewport();
  await page.screenshot({
    path: info.outputPath("mobile-station.png"),
    fullPage: true,
  });
  await button("专业").click();
  await button("开始录制").click();
  await expect(page.getByLabel("录制状态")).toBeVisible();
  await expect(button("下一站")).toBeDisabled();
  await expect(map).toBeHidden();
  await expect(page.getByLabel("录制状态")).toContainText("B 路使用板端缓存");
  await expect(page.locator(".waves")).toContainText("实时预览");
  await expect(button("收起波形")).toHaveAttribute("aria-expanded", "true");
  const top = async (sel) => (await page.locator(sel).boundingBox()).y;
  expect(await top(".recording")).toBeLessThan(await top(".waves"));
  const wave = page.frameLocator('iframe[title="CSI 波形"]');
  await expect(wave.locator("#paired")).toHaveAttribute(
    "aria-pressed",
    "false",
  );
  await page.screenshot({ path: info.outputPath("phone-progress.png") });
  await expect(button("整组通过")).toBeVisible({ timeout: 20000 });
  await expect(page.locator(".waves")).toContainText("归档回放");
  await expect(page.getByPlaceholder("A 路判断依据")).toHaveValue(/P05/);
  await expect(page.getByPlaceholder("B 路判断依据")).toHaveValue(/P05/);
  await expect(button("整组拒收")).toBeDisabled();
  await expect(wave.locator("#common")).toHaveText("100 对");
  const expectFullWave = async () => {
    await expect(button("收起波形")).toHaveAttribute("aria-expanded", "true");
    await expect
      .poll(() =>
        page.locator(".signal").evaluate((panel) => {
          const frame = panel.querySelector("iframe").contentDocument;
          const doc = frame.documentElement;
          return (
            panel.scrollHeight <= panel.clientHeight &&
            doc.scrollHeight <= doc.clientHeight
          );
        }),
      )
      .toBe(true);
  };
  await expectFullWave();
  await expect(wave.locator("#align")).toBeHidden();
  await wave.locator("#tune").click();
  await expect(wave.locator("#align")).toBeVisible();
  await wave.locator("#tune").click();
  await page.screenshot({ path: info.outputPath("phone-review.png") });
  await narrow(345);
  await page.evaluate(() => window.scrollTo(0, document.body.scrollHeight));
  await expect(button("下一站")).toBeInViewport();
  await page.setViewportSize({ width: 1440, height: 900 });
  await page.evaluate(() => window.scrollTo(0, 0));
  const theme = page.getByLabel("外观主题");
  const beforeResize = events.slice();
  for (const [width, height] of [
    [390, 844],
    [844, 390],
    [1440, 900],
  ]) {
    await page.setViewportSize({ width, height });
    for (const mode of ["light", "dark"]) {
      await theme.selectOption(mode);
      await expect(wave.locator("html")).toHaveAttribute("data-theme", mode);
      await expectFullWave();
      await expect(
        page.getByRole("slider", { name: "回放至第几包" }),
      ).toHaveValue("100");
      await expect(page.locator(".visitStatus")).toHaveText("待复核");
      await expect
        .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
        .toBeLessThanOrEqual(width);
      await page.screenshot({
        path: info.outputPath("review-" + width + "-" + mode + ".png"),
        fullPage: true,
      });
    }
  }
  expect(events).toEqual(beforeResize);
  await theme.selectOption("light");
  await page.screenshot({ path: info.outputPath("review.png") });
  await theme.selectOption("dark");
  await expect(wave.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(wave.locator("#common")).toHaveText("100 对");
  await expect(page.locator(".visitStatus")).toHaveCSS(
    "color",
    "rgb(255, 196, 109)",
  );
  await expect(wave.locator("#paired")).toHaveCSS(
    "color",
    "rgb(137, 189, 255)",
  );
  const key = wave.locator(".pair .scale i").first();
  const gradient = await key.evaluate(
    (el) => getComputedStyle(el).backgroundImage,
  );
  expect(gradient).toContain("rgb(68, 1, 84)");
  expect(gradient).toContain("rgb(253, 231, 37)");
  await page.screenshot({ path: info.outputPath("review-dark.png") });
  const axis = wave.locator("#axis");
  const slider = page.getByRole("slider", { name: "回放至第几包" });
  const heatmap = wave.locator(".pair canvas").first();
  await expect(axis).toHaveValue("all");
  await expect(heatmap).toHaveAttribute("height", "100");
  await expect(wave.locator(".vertical").first().locator("span")).toHaveText([
    "1",
    "25",
    "50",
    "75",
    "100",
  ]);
  await expect(slider).toHaveValue("100");
  await expect(slider).toHaveCSS("padding-right", "0px");
  await expect(slider).toHaveCSS("--played", "100%");
  await slider.press("Home");
  await expect(heatmap).toHaveAttribute("height", "1");
  await expect(
    wave.locator(".vertical").first().locator("span:visible"),
  ).toHaveText(["1"]);
  await slider.press("End");
  await expect(heatmap).toHaveAttribute("height", "100");
  await wave.locator("#showSpace").click();
  const space = wave.locator("#space");
  await expect(space).toBeVisible();
  await expect(space.locator("canvas").first()).toHaveAttribute(
    "height",
    "100",
  );
  expect(
    await space.evaluate(
      (el) =>
        el.getBoundingClientRect().top >
        el.ownerDocument.querySelector(".pair").getBoundingClientRect().bottom,
    ),
  ).toBe(true);
  await axis.selectOption("50");
  await expect(heatmap).toHaveAttribute("height", "50");
  await expect(space.locator("canvas").first()).toHaveAttribute("height", "50");
  await expect(wave.locator("#common")).toHaveText("50 对");
  await axis.selectOption("200");
  await expect(heatmap).toHaveAttribute("height", "100");
  await axis.selectOption("time");
  await expect(heatmap).toHaveAttribute("height", "200");
  await wave.locator("#showSpace").click();
  await axis.selectOption("all");
  await expect(heatmap).toHaveAttribute("height", "100");
  await wave.locator("#template").click();
  await expect(wave.locator("#templateInfo")).toBeVisible();
  await expectFullWave();
  await button("收起波形").click();
  await expect(button("展开全部波形")).toHaveAttribute(
    "aria-expanded",
    "false",
  );
  await button("地图").click();
  await button("CSI 波形").click();
  await expectFullWave();
  await theme.selectOption("system");
  await page.emulateMedia({ colorScheme: "light" });
  await expect(wave.locator("html")).toHaveAttribute("data-theme", "light");
  await expect(wave.locator("#paired")).toHaveCSS("color", "rgb(1, 58, 137)");
  await expect(key).toHaveCSS("background-image", gradient);
  await wave.locator("#mode").selectOption("cir");
  await expect(wave.locator("#horizontal")).toContainText("相对时延");
  // Change display and theme together while the new response is still in flight.
  await wave.locator("#mode").selectOption("polar");
  await page.emulateMedia({ colorScheme: "dark" });
  await expect(wave.locator("html")).toHaveAttribute("data-theme", "dark");
  await expect(wave.locator("#horizontal")).toContainText("子载波");
  await expect(key).toHaveCSS("background-image", gradient);
  await button("整组通过").click();
  await expect(page.getByText("已通过", { exact: true })).toBeVisible();
  await expect(page.locator(".visitStatus")).toHaveCSS(
    "color",
    "rgb(88, 214, 171)",
  );
  await expect(canvas).toBeVisible();
  await expect(canvas).toHaveAttribute("data-proof", "original");
  await expect(button("俯视")).toHaveClass(/on/);
  await expect(page.getByLabel("全计划已采样站次")).toHaveJSProperty(
    "value",
    1,
  );
  await button("质检详情").click();
  await expect(page.getByText("原始频响稳定性")).toBeVisible();
  await button("停止会话").click();
  await expect
    .poll(() => events)
    .toEqual(["sessions", "runs", "reviews", "stop"]);
  await info.attach("field-actions", {
    body: JSON.stringify(events),
    contentType: "application/json",
  });
  await expect(page.getByText("设备已停发")).toBeVisible();
  await page.getByText("第 2 站", { exact: true }).click();
  await page.getByLabel("跳转站号").fill("18");
  await button("前往").click();
  await expect(page.getByText("第 18 站", { exact: true })).toBeVisible();
  await expect(canvas).toHaveAttribute("data-proof", "original");
  expect(fullMaps).toHaveLength(1);

  // Open the waveform before the archived review finishes loading.
  let release;
  const pending = new Promise((resolve) => (release = resolve));
  await page.route(
    "**/api/v1/packages/*/reviews",
    async (route) => {
      await pending;
      await route.continue();
    },
    { times: 1 },
  );
  await page.goto("/#station/" + stops[1].station_id);
  await expect(page.getByText("第 2 站", { exact: true })).toBeVisible();
  await button("CSI 波形").click();
  release();
  await expect(wave.locator("#common")).toHaveText("100 对");
  await expectFullWave();
  expect(errors).toEqual([]);
});

test("筛选跨页站次、连接失败提示与整组接受后切站", async ({ page }, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(80000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const { stops, name, plan_version_id, send } = await publish(page, 36);
  for (const s of [stops[0], stops[2]])
    await send(
      "stations/" + s.station_id + "/skip",
      { reason: "绕过障碍", plan_version_id },
      s.version,
    );
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.goto("/");
  await page.locator(".project").filter({ hasText: name }).click();
  await button("采集计划").click();
  await page.getByLabel("仅显示未采集").check();
  await page.getByLabel("接受后自动切换下一站").check();
  const row = page.locator(".lined.visit");
  await expect(row.first()).toContainText("#2");
  await expect(row.nth(1)).toContainText("#4");
  await button("下一页").click();
  await expect(row.first()).toContainText("#33");
  await page.getByLabel("外观主题").selectOption("dark");
  await page.screenshot({ path: info.outputPath("plan-filter.png") });
  await button("开始现场采集").click();
  await expect(page.locator(".ordinal strong")).toHaveText("第 2 站");
  await expect(button("上一站")).toBeDisabled();
  await button("下一站").click();
  await expect(page.locator(".ordinal strong")).toHaveText("第 4 站");
  await button("上一站").click();
  await expect(page.locator(".ordinal strong")).toHaveText("第 2 站");
  await page.route(
    "**/sessions/preflight",
    (r) =>
      r.fulfill({
        status: 409,
        json: {
          error: { message: "无线接收板未应答", code: "DEVICE_OFFLINE" },
        },
      }),
    { times: 1 },
  );
  await button("连接任务设备").click();
  await expect(page.locator(".stationPanel [role=alert]")).toContainText(
    "无线接收板未应答",
  );
  await page.screenshot({ path: info.outputPath("connection-fault.png") });
  await button("连接任务设备").click();
  const arrived = page.getByRole("button", { name: "现场环境已就绪" });
  await arrived.click();
  await button("开始录制").click();
  await expect(button("整组通过")).toBeVisible({ timeout: 20000 });
  await button("整组通过").click();
  await expect(page.locator(".ordinal strong")).toHaveText("第 4 站");
  await expect(button("上一站")).toBeDisabled();
  await expect(arrived).toHaveAttribute("aria-pressed", "false");
  await expect(button("开始录制")).toBeDisabled();
  await button("停止会话").click();
  await expect(page.locator(".stationPanel")).toContainText("设备已停发");
  expect(errors).toEqual([]);
});

test("到访切页、调序和切换筛选不会启动录制，重新选站需重新确认", async ({
  page,
}) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(60000);
  const { queue } = await publish(page, 13, false, 0);
  const { queue_id } = await queue();
  const writes = [];
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/(start|runs|reorder)$/.test(r.url()))
      writes.push(r.url().split("/").at(-1));
  });
  await page.goto("/#queue/" + queue_id);
  const button = (name) => page.getByRole("button", { name, exact: true });
  const ready = page.getByRole("button", { name: "现场环境已就绪" });
  await button("专业").click();
  await ready.click();
  await expect(ready).toHaveAttribute("aria-pressed", "true");
  await page.getByText(/全部到访与排序/).click();
  const rows = page.getByRole("button", { name: /^#\d+\s/ });
  await expect(rows).toHaveCount(12);
  const second = (await rows.nth(1).innerText()).slice(2).trim();
  await button("到访下移").first().click();
  await expect(rows.first()).toContainText(second);
  await button("下一页").click();
  await expect(rows).toHaveCount(1);
  await rows.first().click();
  await expect(
    page.getByRole("heading", { name: /第 13 \/\s*13 次到访/ }),
  ).toBeVisible();
  await button("现场设置").click();
  await page.getByLabel("仅显示未采集").check();
  await expect(rows).toHaveCount(12);
  await expect(button("到访下移")).toHaveCount(0);
  await button("前往待采站").click();
  await expect(ready).toHaveAttribute("aria-pressed", "false");
  await expect(button("确认并开始本站")).toBeDisabled();
  expect(writes).toEqual(["reorder"]);
});

test("联合队列，同点跨 Task 逐组审核与集中复核", async ({ page }, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(90000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const button = (name) => page.getByRole("button", { name, exact: true });
  for (const mode of ["each", "visit"]) {
    const { name } = await publish(page, 1, true);
    if (mode === "visit")
      await page.evaluate(() => localStorage.removeItem("csiProject"));
    await page.goto("/");
    await page.locator(".project").filter({ hasText: name }).click();
    await button("采集计划").click();
    await button("联合队列").click();
    await expect(page.getByLabel("人工审核")).toHaveValue("each");
    await page.getByLabel("人工审核").selectOption(mode);
    await page.getByLabel("已核对相同板卡").check();
    await page.getByRole("button", { name: /预览队列.*2 项/ }).click();
    await expect(button("保存并查看队列")).toBeVisible();
    if (mode === "each")
      await page.screenshot({ path: info.outputPath("preview.png") });
    await button("保存并查看队列").click();
    await expect(page.locator(".configuration article")).toHaveCount(2);
    await button("核验本站设备").click();
    await expect(button("确认并开始本站")).toBeDisabled();
    await page.getByRole("button", { name: "现场环境已就绪" }).click();
    if (mode === "visit") {
      await page.getByLabel("外观主题").selectOption("dark");
      await page.setViewportSize({ width: 390, height: 844 });
      await page.screenshot({
        path: info.outputPath("phone.png"),
        fullPage: true,
      });
      expect(
        await page.evaluate(() => document.documentElement.scrollWidth),
      ).toBeLessThanOrEqual(390);
    }
    await button("确认并开始本站").click();
    if (mode === "each") {
      for (let i = 1; i <= 2; i++) {
        await expect(button("整组通过")).toBeEnabled({ timeout: 18000 });
        if (i === 1)
          await page.screenshot({
            path: info.outputPath("review.png"),
            fullPage: true,
          });
        await button("整组通过").click();
        await expect(page.locator(".console")).toContainText(i + " / 2 组通过");
      }
    } else {
      const pick = page.getByLabel("勾选通过");
      await expect(pick).toHaveCount(2, { timeout: 22000 });
      await expect(button("通过已选 0 组")).toBeDisabled();
      await button("勾选合格组（2）").click();
      await expect(pick.first()).toBeChecked();
      await expect(pick.last()).toBeChecked();
      await pick.first().uncheck();
      await expect(button("通过已选 1 组")).toBeEnabled();
      await pick.first().check();
      await button("通过已选 2 组").click();
    }
    await expect(page.locator(".console")).toContainText("2 / 2 组通过");
    await expect(page.locator(".console")).toContainText("已完成");
    await button("队列列表").click();
    await expect(page.getByLabel("人工审核")).toBeVisible();
  }
  expect(errors).toEqual([]);
});

test("总览与补采按需导航，窄屏简洁模式保留实测起点且不重复启动", async ({
  page,
}, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(110000);
  const errors = [],
    starts = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (r.method() === "POST" && /\/(runs|start)$/.test(r.url()))
      starts.push(r.url());
  });
  await page.addInitScript(() => {
    Object.defineProperty(navigator, "wakeLock", {
      value: {
        request: async () => {
          throw new Error("拒绝");
        },
      },
    });
    Object.defineProperty(navigator, "vibrate", { value: undefined });
  });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const { name } = await publish(page, 2);
  await page.setViewportSize({ width: 320, height: 760 });
  await page.goto("/#overview");
  const job = page.locator(".job").filter({ hasText: name });
  await expect(job).toContainText("0 / 2 格");
  const fits = async () =>
    expect(
      await page.evaluate(() => document.documentElement.scrollWidth),
    ).toBeLessThanOrEqual(page.viewportSize().width);
  await fits();
  await job.click();
  await expect(page.locator(".cell")).toHaveCount(2);
  await fits();
  await page.locator("thead button").first().click();
  await expect(page.locator("h1")).toContainText("Task 看板");
  await page.locator(".cell button").first().click();
  await button("进入站次与回放").click();
  await expect(button("简洁")).toBeVisible();
  await button("简洁").click();
  await expect(page.getByLabel("移动指引")).toContainText("按计划摆位");
  await fits();
  await button("返回").click();
  await expect(page.locator(".cell.focused")).toHaveCount(1);
  await button("返回 Job").click();
  await button("选本页可补采格").click();
  await button("预览补采队列").click();
  await button("创建并查看队列").click();
  await expect(button("简洁")).toHaveAttribute("aria-pressed", "true");
  await button("现场设置").click();
  await expect(page.getByLabel("振动", { exact: true })).toBeDisabled();
  await page.getByLabel("屏幕常亮").check();
  await expect(page.getByLabel("现场提醒设置")).toContainText("系统未允许常亮");
  await page.getByLabel("通过后切站").check();
  await page.getByLabel("录制开始", { exact: true }).uncheck();
  await button("现场设置").click();
  await fits();
  expect(starts).toHaveLength(0);
  await page.locator(".placements summary").click();
  await page.getByLabel("填写实测位置").last().check();
  await page.getByLabel("B X", { exact: true }).fill("1.25");
  await page.locator(".placements summary").click();
  await button("现场环境已就绪").click();
  await expect(button("确认并开始本站")).toBeEnabled();
  await button("现场环境已就绪").click();
  await expect(button("确认并开始本站")).toBeDisabled();
  await button("现场环境已就绪").click();
  await button("确认并开始本站").click();
  await button("专业").click();
  await button("简洁").click();
  await expect(button("整组通过")).toBeEnabled({ timeout: 28000 });
  await button("整组通过").click();
  await expect(page.getByLabel("移动指引")).toContainText("向南 0.25 m");
  await expect(page.getByLabel("移动指引")).toContainText("向东 1.00 m");
  await expect(page.getByLabel("移动指引")).toContainText("上站实测 R01");
  await expect(button("核验本站设备")).toBeVisible();
  await page.getByLabel("外观主题").selectOption("dark");
  await page.setViewportSize({ width: 390, height: 844 });
  await fits();
  await page.screenshot({
    path: info.outputPath("movement.png"),
    fullPage: true,
  });
  await page.reload();
  await expect(page.getByLabel("移动指引")).toContainText("按计划摆位");
  expect(starts).toHaveLength(1);
  await button("返回").click();
  await expect(page.locator(".meters")).toContainText("1 / 2 格");
  await page.locator("header").getByRole("button", { name: "总览" }).click();
  await expect(job).toContainText("1 / 2 格");
  expect(errors).toEqual([]);
});
