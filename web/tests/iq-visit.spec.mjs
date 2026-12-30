import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";
test.skip(
  !!process.env.LAB_TEST_CODE || process.env.LAB_TEST_IQ !== "1",
  "仅在临时 Hub 的 S31 模拟器上执行",
);
async function launch(page, rounds = [1, 2, 3]) {
  const press = (name) =>
    page.getByRole("button", { name, exact: true }).click({ timeout: 10000 });
  const add = async (kind) => {
    await press("新建 Job");
    await page.getByLabel("采集类型").selectOption(kind);
    await press("创建并布点");
    await expect(
      page.locator('.viewport[aria-busy="false"] canvas'),
    ).toBeVisible();
  };
  const point = async (name, x, count = 1) => {
    await press("单点");
    await page.getByLabel("单点X").fill(String(x));
    await press("预览" + name + "列");
    await press("保存 1 个 " + name);
    await expect(
      page.getByText("已保存 " + count, { exact: true }),
    ).toBeVisible();
  };
  const lock = async () => {
    await press("采集计划");
    await press("锁定并进入采集计划");
    await expect(page.getByText("预览 IQ 计划")).toBeVisible();
  };
  await page.goto("/");
  await press("新建项目");
  await page.getByLabel("项目名称").fill("IQ-" + randomUUID().slice(0, 8));
  await page.getByPlaceholder("例如 教四 115").fill("测试");
  await page.getByLabel("场景说明").fill("IQ");
  await page.getByLabel("空场景").check();
  await press("创建项目");
  await add("listen");
  await point("UE 终端点", 1);
  await lock();
  const ids = [];
  for (const name of ["监听甲", "监听乙", "监听丙"].slice(0, rounds.length)) {
    await page.getByLabel("任务名称").fill(name);
    await page.getByLabel("每站轮数").fill(String(rounds[ids.length]));
    const board = page.getByLabel("接收板 R1");
    await board.selectOption(
      await board
        .locator("option")
        .filter({ hasText: "S31" })
        .first()
        .getAttribute("value"),
    );
    await page.getByLabel("静默范围").selectOption("window");
    await press("预览 IQ 计划");
    const pending = page.waitForResponse((r) =>
      r.url().endsWith("/iq/plans/publish"),
    );
    await press("发布 IQ 计划");
    ids.push((await (await pending).json()).station_ids[0]);
    await expect(
      page.locator("details summary").filter({ hasText: name }),
    ).toBeVisible();
  }
  await page.setViewportSize({ width: 390, height: 844 });
  const panel = page
    .locator("details")
    .filter({ has: page.locator("summary").filter({ hasText: "监听甲" }) })
    .first();
  await panel.locator("summary").first().click();
  await expect(
    panel.getByText(rounds.length > 1 ? "本站联合采集" : "核验本站 IQ 设备"),
  ).toBeVisible();
  return { panel, ids };
}
test("S31 短窗实收奇数字节时保留前两轮回放，IQB1 缺少释放回执时跳过末轮", async ({
  page,
}) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(12000);
  const { panel } = await launch(page, [3]);
  const press = (name) =>
    panel.getByRole("button", { name, exact: true }).click();
  await page.route(
    "**/api/v1/iq/stations/*/prepare",
    async (route) => {
      const response = await route.fetch();
      const data = await response.json();
      data.preflight.readout = "iqb1";
      data.preflight.experimental = true;
      await route.fulfill({ response, json: data });
    },
    { times: 1 },
  );
  await press("核验本站 IQ 设备");
  await expect(panel).toContainText("S31 IQB1 分块回读试验 · 短窗 179,456 对");
  await expect(panel).not.toContainText("90 秒");
  await press("刷新站次");
  await press("核验本站 IQ 设备");
  await expect(panel).toContainText("S31 常规串口回读 · 短窗 179,456 对");
  // Only the simulator runs. Alter GET responses to model two distinct
  // failures after two complete rounds without changing any archive.
  let blocks = false;
  const requested = [];
  page.on("request", (r) => {
    const u = new URL(r.url());
    if (u.pathname.endsWith("/preview") && u.pathname.includes("/iq/runs/"))
      requested.push(u.searchParams.get("round_no"));
  });
  await page.route("**/api/v1/iq/runs/*", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    if (data.state !== "pending_review") return route.fulfill({ response });
    data.state = "incomplete";
    data.recovery = { recovery: "isolated" };
    if (blocks) {
      data.snapshot.preflight.readout = "iqb1";
      data.recovery.iqb1 = [true, true, false].map((ok) => ({
        released: ok,
        identity_confirmed: ok,
      }));
    } else {
      const last = data.segments[2];
      last.error = "串口短读";
      last.metadata.byte_count = 358837;
      last.metadata.sample_count = 179418;
      last.metadata.valid_range = [0, 0];
    }
    await route.fulfill({ response, json: data });
  });
  await panel.getByLabel("已核对本站位置与接线").check();
  await press("确认并开始 IQ 接收");
  const checkGap = async (root) => {
    await expect(root).toContainText("第 3 轮未通过完整性校验");
    await expect(root).toContainText("实收 358,837 / 358,912 字节，缺 75 字节");
    await expect(root).toContainText("有 1 字节无法配成 I/Q 对");
    await expect(root).toContainText("板卡恢复未确认");
    await expect(root.getByLabel("波形回放").locator("option")).toHaveText([
      "第 1 轮",
      "第 2 轮",
    ]);
    await expect(root.getByRole("link", { name: /H5/ })).toHaveCount(0);
    await expect(root.locator(".iqPlots")).toBeVisible();
  };
  await checkGap(panel);
  await expect(panel).toContainText("2 / 3 轮可回放");
  await expect(panel.getByText("通过本组")).toHaveCount(0);
  await panel.getByLabel("波形回放").selectOption("2");
  await expect(panel.locator(".iqPlots")).toBeVisible();
  const run = await panel.getByLabel("本站录制").inputValue();
  await page.route("**/api/v1/iq/records?*", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    const item = data.items.find((r) => r.run_id === run);
    item.valid_rounds = 2;
    item.state = "incomplete";
    await route.fulfill({ response, json: data });
  });
  await page.getByRole("button", { name: "数据", exact: true }).click();
  await page.getByRole("button", { name: "IQ", exact: true }).click();
  const records = page.getByRole("region", { name: "IQ 记录" });
  const item = records.locator('[data-run="' + run + '"]');
  await item.click();
  await checkGap(records);
  await records.getByRole("button", { name: "返回记录" }).click();
  blocks = true;
  await item.click();
  await expect(records).toContainText("S31 IQB1 分块回读试验 · 短窗");
  await expect(records).toContainText("第 3 轮缓存释放或板卡身份待核对");
  await expect(records).not.toContainText("缺 75 字节");
  await expect(records.getByLabel("波形回放").locator("option")).toHaveText([
    "第 1 轮",
    "第 2 轮",
  ]);
  await expect(records.locator(".iqPlots")).toBeVisible();
  expect(requested).toEqual(["1", "2", "1", "1"]);
});

test("S31 联合到访核验区分 IQB1 短窗与长窗", async ({ page }) => {
  test.setTimeout(120000);
  const { panel } = await launch(page);
  await page.route("**/api/v1/iq/stations/*/visit/prepare", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    data.iqb1_rounds = data.rounds;
    data.iqb1_short_rounds = 1;
    await route.fulfill({ response, json: data });
  });
  const prepare = panel.getByRole("button", { name: "核验所选配置" });
  await prepare.click();
  await expect(panel).toContainText("短窗 1 轮");
  await expect(panel).not.toContainText("90 秒");
  await panel.getByLabel("审核方式").selectOption("batch");
  await prepare.click();
  await expect(panel).toContainText("长窗 5 轮");
  await expect(panel).toContainText("台架长窗回读曾用约 90 秒");
});

test("同站多组拒收后连续补采，跨配置只复核已选录制并保留原批注", async ({
  page,
}) => {
  test.setTimeout(120000);
  const errors = [],
    starts = [],
    reviewed = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (r.url().endsWith("/start")) starts.push(r.postDataJSON());
    if (r.url().endsWith("/review")) reviewed.push(r.url().split("/").at(-2));
  });
  const { panel, ids } = await launch(page);
  const press = (name) =>
    panel.getByRole("button", { name, exact: true }).click();
  const item = (name) => panel.locator(".line").filter({ hasText: name });
  const select = (name) =>
    item(name).getByRole("button", { name: "复核本组" }).click();
  const chart = panel.locator(".iqPlots"),
    context = panel.locator(".record-context"),
    past = panel.getByLabel("本站录制");
  const prepare = async (expected) => {
    const pending = page.waitForResponse((r) =>
      r.url().endsWith("/visit/prepare"),
    );
    await press("核验所选配置");
    expect((await (await pending).json()).station_ids).toEqual(expected);
  };
  const start = async (expected) => {
    await prepare(expected);
    await panel.getByLabel("已确认同站位置与采集范围").check();
    await press("开始本站 " + expected.length + " 组");
    await expect(panel.getByText("复核本组")).toHaveCount(expected.length, {
      timeout: 15000,
    });
    await expect(chart).toHaveCount(0);
  };
  const open = async (name) => {
    await select(name);
    await expect(context).toContainText(name);
    await expect(chart).toBeVisible();
    await expect(panel.getByLabel("审核批注")).toHaveValue("");
    return await past.inputValue();
  };
  const reject = async (name, note) => {
    const key = await open(name);
    await panel.getByLabel("审核批注").fill(note);
    await press("拒收本组");
    await expect(item(name)).toContainText("已拒收");
    expect(reviewed.at(-1)).toBe(key);
    return key;
  };
  const refreshed = page.waitForResponse((r) => r.url().endsWith("/visit"));
  await press("刷新站次");
  await refreshed;
  await expect(panel.getByText("核验本站 IQ 设备")).toHaveCount(0);
  await expect(panel.getByLabel("审核方式")).toHaveValue("manual");
  await panel.getByLabel("审核方式").selectOption("batch");
  await start(ids);
  const first = await open("监听甲");
  await panel.getByLabel("审核批注").fill("未提交");
  await page.route(
    "**/api/v1/iq/runs/*",
    (route) =>
      route.fulfill({
        status: 409,
        json: { error: { message: "模拟记录读取失败" } },
      }),
    { times: 1 },
  );
  await select("监听乙");
  await expect(panel.getByText("模拟记录读取失败")).toBeVisible();
  await expect(panel.getByText("拒收本组")).toHaveCount(0);
  await expect(panel.getByText("通过本组")).toHaveCount(0);
  await expect(chart).toHaveCount(0);
  await expect(past).toHaveCount(0);
  await page.route(
    "**/api/v1/iq/runs/*",
    async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        response,
        json: { ...(await response.json()), station_id: ids[0] },
      });
    },
    { times: 1 },
  );
  await select("监听乙");
  await expect(
    panel.getByText("录制与所选配置不符，请刷新站次。"),
  ).toBeVisible();
  await expect(panel.getByText("拒收本组")).toHaveCount(0);
  await expect(chart).toHaveCount(0);
  expect(reviewed).toEqual([]);
  expect(await open("监听甲")).toBe(first);
  // The Hub persisted this approval, but its response did not reach the client.
  await page.route(
    "**/api/v1/iq/runs/*/review",
    async (route) => {
      const response = await route.fetch();
      expect(response.ok()).toBe(true);
      await route.fulfill({
        status: 503,
        json: { error: { message: "模拟审核回执丢失" } },
      });
    },
    { times: 1 },
  );
  await press("通过本组");
  await expect(panel.getByText(/请刷新站次并核对审核结果/)).toBeVisible();
  await expect(panel.getByText("拒收本组")).toHaveCount(0);
  await expect(item("监听甲")).toContainText("已通过");
  await page.reload();
  await page.getByRole("button", { name: "采集计划", exact: true }).click();
  await panel.locator("summary").first().click();
  await expect(panel.getByText("复核本组")).toHaveCount(2);
  await expect(item("监听甲")).toContainText("已通过");
  expect(starts).toHaveLength(1);
  const second = await reject("监听乙", "乙第一次异常");
  const third = await reject("监听丙", "丙第一次异常");
  expect(reviewed).toEqual([first, second, third]);
  await expect(panel.getByLabel("本次范围")).toHaveValue("rejected");
  await panel.getByLabel("审核方式").selectOption("manual");
  await prepare([ids[1]]);
  await panel.getByLabel("审核方式").selectOption("batch");
  await expect(panel.getByText("开始本站 1 组")).toHaveCount(0);
  await start(ids.slice(1));
  await expect(item("监听甲")).toContainText("已通过");
  const retry = await open("监听乙");
  expect(retry).not.toBe(second);
  await expect(past.locator("option")).toHaveCount(2);
  await past.selectOption(second);
  await expect(context).toContainText("历史录制");
  await expect(panel.getByText("审核批注 · 乙第一次异常")).toBeVisible();
  await expect(panel.getByText("拒收本组")).toHaveCount(0);
  await past.selectOption(retry);
  await expect(context).toContainText("最新录制");
  await press("通过本组");
  await expect(item("监听乙")).toContainText("已通过");
  const last = await open("监听丙");
  await press("通过本组");
  await expect(item("监听丙")).toContainText("已通过");
  expect(reviewed).toEqual([first, second, third, retry, last]);
  expect(starts.map((s) => s.scope)).toEqual(["remaining", "rejected"]);
  expect(errors).toEqual([]);
});

test("IQ 现场队列在手机宽度恢复站次和筛选，跨组复核后只补拒收，刷新不恢复授权", async ({
  page,
}) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(12000);
  const { ids } = await launch(page);
  const writes = [],
    errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (r.method() === "POST" && r.url().includes("/api/v1/iq/"))
      writes.push(r.url().split("/").at(-1));
  });
  await page.setViewportSize({ width: 360, height: 800 });
  const button = (name) => page.getByRole("button", { name, exact: true });
  const link = (name) => page.getByRole("link", { name, exact: true });
  const list = page.getByRole("region", { name: "站次配置" });
  const row = (name) => list.getByRole("link").filter({ hasText: name });
  const line = (name) => page.locator(".line").filter({ hasText: name });
  const visit = page.getByLabel("已确认同站位置与采集范围");
  const enter = async (name) => {
    await row(name).click();
    await expect(page.getByText("本站联合采集")).toBeVisible();
  };
  const fits = async () =>
    expect(
      await page.evaluate(
        () => document.documentElement.scrollWidth <= innerWidth,
      ),
    ).toBe(true);
  await link("IQ 现场队列").click();
  await expect(list.getByRole("link")).toHaveCount(3);
  await expect(button("未完成 3")).toBeVisible();
  await fits();
  await enter("监听乙");
  await expect(page).toHaveURL(new RegExp(ids[1] + "$"));
  await page.getByLabel("审核方式").selectOption("batch");
  await button("核验所选配置").click();
  await visit.check();
  await expect(button("开始本站 3 组")).toBeEnabled();
  await page.reload();
  await expect(page.getByLabel("审核方式")).toHaveValue("manual");
  await expect(visit).toHaveCount(0);
  expect(writes).toEqual(["prepare"]);
  await button("核验所选配置").click();
  await visit.check();
  const summary = page.locator("details summary").filter({ hasText: "监听乙" });
  await summary.click();
  await expect(visit).toHaveCount(0);
  await summary.click();
  await expect(button("核验所选配置")).toBeEnabled();
  // A read-only progress refresh must not re-arm a late prepare response.
  let respond;
  const hold = new Promise((resolve) => {
    respond = resolve;
  });
  await page.route(
    "**/api/v1/iq/stations/*/visit/prepare",
    async (route) => {
      const response = await route.fetch();
      await hold;
      await route.fulfill({ response });
    },
    { times: 1 },
  );
  const waiting = page.waitForRequest((r) =>
    r.url().endsWith("/visit/prepare"),
  );
  await button("核验所选配置").click();
  await waiting;
  await page.evaluate(() => {
    Object.defineProperty(document, "hidden", {
      configurable: true,
      value: true,
    });
    document.dispatchEvent(new Event("visibilitychange"));
  });
  respond();
  await expect(button("刷新进度")).toBeEnabled();
  await page.evaluate(() => {
    delete document.hidden;
    document.dispatchEvent(new Event("visibilitychange"));
  });
  await expect(visit).toHaveCount(0);
  await page.getByLabel("审核方式").selectOption("batch");
  await button("核验所选配置").click();
  await expect(button("开始本站 3 组")).toBeDisabled();
  await visit.check();
  await button("开始本站 3 组").click();
  await expect(button("复核本组")).toHaveCount(3);
  await link("返回现场队列").click();
  await button("待复核 3").click();
  await expect(button("待复核 3")).toHaveAttribute("aria-pressed", "true");
  await enter("监听甲");
  await expect(page.locator(".iqPlots")).toBeVisible();
  await button("通过本组").click();
  await expect(line("监听甲")).toContainText("已通过");
  for (const [name, id] of [
    ["监听乙", ids[1]],
    ["监听丙", ids[2]],
  ]) {
    await line(name).getByRole("button", { name: "复核本组" }).click();
    await expect(page).toHaveURL(new RegExp(id + "$"));
    await expect(page.locator(".record-context")).toContainText(name);
    await expect(page.locator(".iqPlots")).toBeVisible();
    await page.getByLabel("审核批注").fill(name + " 异常");
    await button("拒收本组").click();
    await expect(line(name)).toContainText("已拒收");
  }
  await fits();
  await link("返回现场队列").click();
  await expect(button("待复核 0")).toHaveAttribute("aria-pressed", "true");
  await expect(list).toContainText("当前筛选下没有配置");
  await button("仅拒收 2").click();
  await expect(list.getByRole("link")).toHaveCount(2);
  await expect(row("监听甲")).toHaveCount(0);
  await enter("监听乙");
  await expect(page.getByLabel("本次范围")).toHaveValue("rejected");
  await page.getByLabel("审核方式").selectOption("batch");
  const wait = page.waitForResponse((r) => r.url().endsWith("/visit/prepare"));
  await button("核验所选配置").click();
  expect((await (await wait).json()).station_ids).toEqual(ids.slice(1));
  await visit.check();
  await button("开始本站 2 组").click();
  await expect(button("复核本组")).toHaveCount(2);
  await page.reload();
  await expect(page.locator(".record-context")).toContainText("监听乙");
  await expect(page.getByLabel("本站录制").locator("option")).toHaveCount(2);
  await expect(button("通过本组")).toBeEnabled();
  await link("返回现场队列").click();
  await expect(button("仅拒收 0")).toHaveAttribute("aria-pressed", "true");
  await expect(button("待复核 2")).toBeVisible();
  await expect(button("已通过 1")).toBeVisible();
  await button("返回采集计划").click();
  await expect(link("IQ 现场队列")).toBeVisible();
  expect(writes).toEqual([
    "prepare",
    "prepare",
    "prepare",
    "prepare",
    "start",
    "review",
    "review",
    "review",
    "prepare",
    "start",
  ]);
  expect(errors).toEqual([]);
});
