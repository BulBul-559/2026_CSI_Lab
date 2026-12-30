import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

// The bytes can be safe on disk even when release or the return to CSI fails.
function interruptedSnapshot(released) {
  return {
    state: "incomplete",
    rounds: 1,
    segments: [
      {
        round_no: 1,
        error: null,
        metadata: {
          byte_count: 358912,
          sample_count: 179456,
          expected_pairs: 179456,
        },
        quality: { warnings: [] },
      },
    ],
    error: released ? "回切未确认" : "WFREE 未确认",
    recovery: {
      recovery: "isolated",
      iqw1: [{ released, wire: { release_ack: released } }],
    },
  };
}

async function forbidInvalidPlayback(page) {
  const calls = [];
  await page.route("**/api/v1/iq/runs/*/preview?*", (route) => {
    calls.push(route.request().url());
    return route.fulfill({
      status: 409,
      json: { error: { message: "不应请求未完成段" } },
    });
  });
  return calls;
}

test.skip(!!process.env.LAB_TEST_CODE, "临时 Hub 的本机入口");
test("无线监听预设只发布计划，核验与单轮启动分别授权，异常不重发", async ({
  page,
}) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(8000);
  const errors = [],
    commands = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("request", (r) => {
    if (
      r.method() === "POST" &&
      /\/(?:start|prepare|probe-bridge|mode-operations)$/.test(r.url())
    )
      commands.push(r.url().split("/").at(-1));
  });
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
  await page.getByLabel("每站轮数").fill("4");
  await page.getByLabel("最短轮间隔 (ms)").fill("2000");
  await page.getByLabel("同步要求").selectOption("trigger");
  await press("C5 无线监听 · 单轮");
  const rx = await page.getByLabel("接收板 R1").inputValue();
  const bridge = await page.getByLabel("桥接板").inputValue();
  expect(bridge).not.toBe(rx);
  await expect(page.getByLabel("参考板")).toHaveCount(0);
  await expect(page.getByLabel("静默范围")).toHaveCount(0);
  const preview = page.waitForRequest("**/api/v1/iq/plans/preview");
  await press("预览 IQ 计划");
  expect((await preview).postDataJSON().plan).toMatchObject({
    source: "listen",
    center_hz: 2462000000,
    control_path: "wireless",
    data_path: "wireless",
    silence: "window",
    bridge,
    capture: {
      mode: "snapshot",
      rounds: 1,
      interval: "after_drain",
      interval_us: 0,
    },
    sync: { method: "free", required: "none" },
    rx: [{ role: "R1", device: rx, profile: "c5-iq8-20m-179456" }],
    tx_slots: [],
  });
  const published = page.waitForResponse("**/api/v1/iq/plans/publish");
  await press("发布 IQ 计划");
  const plan = await (await published).json();
  const id = plan.station_ids[0];
  const panel = page.locator(".station");
  const prepare = panel.getByRole("button", { name: "核验无线设备" });
  const start = panel.getByRole("button", { name: "确认并开始无线监听" });
  const permission = panel.getByLabel("允许通过桥接板发送 CH11 管理帧核验设备");
  const position = panel.getByLabel(/已核对位置和两块板/);
  const open = () =>
    page
      .locator("details summary")
      .filter({ hasText: "路接收" })
      .first()
      .click();
  const refresh = () => panel.getByRole("button", { name: "刷新站次" }).click();
  let allowed = false;
  await page.route("**/api/v1/iq/plans/*/stations", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    expect(data).toMatchObject({
      readout: "iqw1",
      bridge_device_id: bridge,
      available: false,
    });
    await route.fulfill({
      response,
      json: {
        ...data,
        available: allowed,
        reason: allowed ? null : "未登记无线试验路径",
      },
    });
  });
  await open();
  await expect(panel).toContainText("未登记无线试验路径");
  await expect(prepare).toHaveCount(0);
  allowed = true;
  await refresh();
  await expect(panel).toContainText("采样静默未验证");
  await expect(panel.getByText("本站联合采集")).toHaveCount(0);
  await expect(prepare).toBeDisabled();
  expect(commands).toEqual([]);
  let count = 0;
  // Use real plan, station and history endpoints. Never delegate radio
  // preflight or start to the Hub, even when a simulator is enabled.
  await page.route("**/api/v1/iq/stations/" + id + "/prepare", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      plan_hash: plan.plan_hash,
      management_confirmed: true,
    });
    count++;
    return route.fulfill({
      json: {
        confirmation_id: "confirmation-" + count,
        station_id: id,
        plan_hash: plan.plan_hash,
        expires_at: Date.now() + 60000,
        bridge_device_id: count === 1 ? rx : bridge,
        bridge_device_name: "测试桥",
        rounds: 1,
        bytes_per_round: 358912,
        preflight: {
          readout: "iqw1",
          experimental: true,
          application: "csi",
          board: "C5",
          profile: "c5-iq8-20m-179456",
          physical_id: "abcdef012345",
          bridge_mac: "abcdef012346",
          bridge_boot_id: "aaaaaaaa11112222",
          center_hz: 2462000000,
          sample_rate_hz: 20000000,
          sample_count: 179456,
          silence_verified: false,
        },
      },
    });
  });
  await page.route("**/api/v1/iq/stations/" + id + "/start", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      confirmation_id: "confirmation-2",
      plan_hash: plan.plan_hash,
      position_confirmed: true,
      management_confirmed: true,
    });
    return route.fulfill({
      status: 503,
      json: { error: { message: "模拟回执丢失" } },
    });
  });
  await permission.check();
  await prepare.click();
  await expect(panel.getByRole("alert")).toContainText(
    "预检回执与本站计划或设备路径不符",
  );
  await expect(start).toHaveCount(0);
  await expect(permission).not.toBeChecked();
  await permission.check();
  await prepare.click();
  await expect(panel).toContainText("桥接板 测试桥");
  await expect(panel).toContainText("启动标识末 8 位 11112222");
  await expect(panel).toContainText("接收板将重启进入 IQ");
  await expect(panel).toContainText("不保证严格静默");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(() => panel.evaluate((el) => el.scrollWidth - el.clientWidth))
    .toBeLessThanOrEqual(1);
  await expect(start).toBeDisabled();
  await expect(position).not.toBeChecked();
  await position.check();
  await start.click();
  await expect(panel).toContainText("无线启动结果未确认");
  await expect(start).toHaveCount(0);
  await expect(permission).toHaveCount(0);
  await refresh();
  await expect(prepare).toBeDisabled();
  await expect(permission).not.toBeChecked();
  await page.route("**/api/v1/access/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), local: 0 },
    });
  });
  await page.reload();
  await press("采集计划");
  await open();
  await expect(panel.getByRole("note")).toContainText("PC-A 本机管理入口");
  await expect(panel).toContainText("采样静默未验证");
  await expect(permission).toHaveCount(0);
  await expect(prepare).toHaveCount(0);
  await expect(start).toHaveCount(0);
  await expect
    .poll(() => panel.evaluate((el) => el.scrollWidth - el.clientWidth))
    .toBeLessThanOrEqual(1);
  const calls = await forbidInvalidPlayback(page);
  const failed = {
    ...interruptedSnapshot(false),
    run_id: "frozen",
    station_id: id,
    plan_version_id: plan.plan_version_id,
    created_at: Date.now(),
    snapshot: { preflight: { readout: "iqw1" } },
  };
  await page.route("**/api/v1/iq/stations/" + id + "/runs", (route) =>
    route.fulfill({ json: { items: [failed], next_cursor: null } }),
  );
  await page.route("**/api/v1/iq/runs/frozen", (route) =>
    route.fulfill({ json: failed }),
  );
  await refresh();
  const evidence = panel.getByRole("region", { name: "无线归档证据" });
  await expect(evidence).toContainText("已保全 358,912 字节");
  await expect(evidence).toContainText("缓存释放待核对，CSI 恢复待核对");
  await expect(panel).toContainText("WFREE 未确认");
  await expect(panel).not.toContainText("已归档 1 / 1 轮");
  await expect(panel.getByLabel("波形回放")).toHaveCount(0);
  await expect(panel.getByRole("link", { name: /H5/ })).toHaveCount(0);
  await expect(panel.getByText("通过本组")).toHaveCount(0);
  expect(calls).toEqual([]);
  expect(commands).toEqual(["prepare", "prepare", "start"]);
  expect(errors).toEqual([]);
});

test("已归档无线试验可按桥接板检索，详情保留静默限制", async ({ page }) => {
  const calls = await forbidInvalidPlayback(page);
  const row = {
    run_id: "demo",
    package_id: "batch",
    state: "incomplete",
    project_name: "项目",
    job_name: "无线",
    task_name: "测试",
    ordinal: 1,
    plan_revision: 1,
    location_code: "UE1",
    device_name: "接收板甲",
    created_at: 1700000000000,
    center_hz: 2462000000,
    rounds: 1,
    valid_rounds: 1,
    profile: "c5-iq8-20m-179456",
    order_verified: false,
    readout: "iqw1",
    bridge_device_name: "无线桥乙",
  };
  await page.route("**/api/v1/iq/records?*", (route) => {
    const query = new URL(route.request().url()).searchParams.get("q");
    const items = query === row.bridge_device_name ? [row] : [];
    return route.fulfill({
      json: {
        items,
        total: items.length,
        filters: { projects: [], jobs: [], tasks: [] },
      },
    });
  });
  await page.route("**/api/v1/iq/runs/demo", (route) =>
    route.fulfill({
      json: {
        ...row,
        ...interruptedSnapshot(true),
        reviews: [],
        snapshot: {
          station: { rx: [] },
          bridge_device_name: row.bridge_device_name,
          preflight: {
            readout: "iqw1",
            sample_rate_hz: 20000000,
            order: "QI",
            order_verified: false,
          },
        },
      },
    }),
  );
  await page.goto("/");
  await page.getByRole("button", { name: "数据", exact: true }).click();
  await page.getByRole("button", { name: "IQ", exact: true }).click();
  const panel = page.getByRole("region", { name: "IQ 记录" });
  await expect(panel.getByText(/当前范围没有 IQ 记录/)).toBeVisible();
  await panel.getByLabel("检索 IQ 记录").fill(row.bridge_device_name);
  await panel.getByRole("button", { name: "搜索" }).click();
  await expect(panel).toContainText("无线流程未完成");
  await expect(panel).not.toContainText("1 / 1 轮完整");
  await panel.getByText("无线监听试验 · 桥接 无线桥乙").click();
  await expect(panel).toContainText("窗外有管理通信，采样静默未验证");
  await expect(panel).toContainText("分量顺序未标定");
  await expect(panel).toContainText("已保全 358,912 字节");
  await expect(panel).toContainText("已收到缓存释放回执，CSI 恢复待核对");
  await expect(panel).not.toContainText("1 / 1 轮完整");
  await expect(panel).not.toContainText("尚无通过完整性校验");
  await expect(panel.getByLabel("波形回放")).toHaveCount(0);
  await expect(panel.getByRole("link", { name: /H5/ })).toHaveCount(0);
  expect(calls).toEqual([]);
});
