import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

test.skip(!!process.env.LAB_TEST_CODE, "临时 Hub 的本机管理入口");
async function publish(page, required = "same_event") {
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

  await add("scheduled");
  await point("UE 终端点", 1);
  await point("UE 终端点", 3, 2);
  await point("UE 终端点", 4, 3);
  await press("BS 基站点");
  await point("BS 基站点", 2);
  await lock();
  await press("C5 发 · C5 和 S31 收");
  await press("添加时隙");
  await page.getByLabel("同步要求").selectOption(required);
  await page.getByLabel(/按点位顺序移动/).check();
  await press("预览 IQ 计划");
  const published = page.waitForResponse("**/api/v1/iq/plans/publish");
  await press("发布 IQ 计划");
  const plan = await (await published).json();
  expect(plan.station_ids).toHaveLength(2);
  return plan;
}
const preflight = {
  readout: "anchor",
  center_hz: 2462000000,
  sample_count: 179456,
  sample_rate_hz: 20000000,
  profile: "dual-iq8-20m-179456",
  order: "QI",
  order_verified: false,
  experimental: true,
};
const lanes = ["C5", "S31"].map((model, i) => ({
  model,
  role: "R" + (i + 1),
  item_id: "item-" + i,
  device_id: "board-" + i,
  order: "QI",
}));
const quality = {
  warnings: [],
  rms_dbfs: -18,
  dc_i: 0,
  dc_q: 0,
  clip_ratio: 0,
  imbalance_db: 0.5,
};
const segments = lanes.map(({ model, role, item_id }, i) => ({
  round_no: 1,
  lane: i + 1,
  error: null,
  metadata: {
    item_id,
    board: model,
    role,
    byte_count: 358912,
    sha256: String(i + 1).repeat(64),
  },
  quality,
}));
function wave(n) {
  return {
    ...preflight,
    quality,
    verified: true,
    duration_ms: 8.9728,
    rate_hz: 20000000,
    crc32: String(n).repeat(8),
    sha256: segments[n - 1].metadata.sha256,
    waveform: {
      time_ms: [0, 4],
      i_min: [-7, -10],
      i_max: [1, 3],
      q_min: [-5, -9],
      q_max: [3, 8],
    },
    spectrum: { freq_hz: [-1e6, 1e6], dbfs: [-49, -51] },
    stft: {
      freq_hz: [-1e6, 1e6],
      time_ms: [0, 4],
      dbfs: [
        [-49, -52],
        [-51, -50],
      ],
      nfft: 2,
    },
  };
}
function snapshot() {
  return {
    run_id: "demo",
    state: "pending_review",
    version: 4,
    rounds: 1,
    reviews: [],
    recovery: {
      anchor: {
        trigger_verified: true,
        storage_confirmed: true,
        restored: true,
      },
    },
    snapshot: { lanes, preflight, station: { rx: [] } },
    segments: structuredClone([segments[1], segments[0]]),
  };
}
function timeoutSnapshot() {
  const run = snapshot();
  run.state = "incomplete";
  run.recovery.anchor.trigger_verified = false;
  run.transmission = { queued: 2, acked: 2, planned: 6, fault: "TIMEOUT" };
  return run;
}
async function checkTimeout(panel) {
  const result = panel.getByRole("region", { name: "发射结果" });
  await expect(result).toContainText("发射超时 · TIMEOUT");
  await expect(result).toContainText("计划 6 帧（参考 1、标记 3、业务 2）");
  for (const text of [
    "已提交 2 帧",
    "成功回调 2 次",
    "未提交 4 帧",
    "发射端回调不能证明两路收到了同一帧。",
  ])
    await expect(result).toContainText(text);
  await expect(panel.getByLabel("接收路回放").locator("option")).toHaveCount(2);
  await expect(panel).toContainText("CRC32 11111111");
  await expect(panel.getByRole("link", { name: /H5/ })).toHaveCount(0);
  await expect
    .poll(() => result.evaluate((el) => el.scrollWidth - el.clientWidth))
    .toBeLessThanOrEqual(1);
}
async function playback(page, run) {
  const calls = [];
  await page.route("**/api/v1/iq/runs/*/preview?*", (route) => {
    const q = new URL(route.request().url()).searchParams;
    calls.push(q.toString());
    const n = Number(q.get("lane"));
    if (run?.decode?.state === "verified" && [1, 2].includes(n))
      return route.fulfill({
        json: {
          ...wave(n),
          order: run.decode.orders[n - 1],
          same_event_verified: true,
          events: [
            { id: "A", role: "marker", first: 500, end: 2500 },
            {
              id: "D1",
              role: "target",
              first: n * 40000,
              end: n * 40000 + 4000,
            },
          ],
        },
      });
    return n === 1 || n === 2
      ? route.fulfill({ json: wave(n) })
      : route.fulfill({ status: 409 });
  });
  return calls;
}
test("IQ 现场队列按已发布计划定位主动站，不绕过禁用、移动端权限或计划版本检查", async ({
  page,
}) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(12000);
  const plan = await publish(page),
    operations = [];
  page.on("request", (r) => {
    if (
      r.url().includes("/api/v1/iq/") &&
      (r.method() !== "GET" || r.url().includes("/visit"))
    )
      operations.push(r.url());
  });
  await page.setViewportSize({ width: 360, height: 780 });
  await page.getByRole("link", { name: "IQ 现场队列" }).click();
  const list = page.getByRole("region", { name: "站次配置" });
  await expect(list.getByRole("link")).toHaveCount(2);
  await list.getByRole("link").filter({ hasText: "第 2 站" }).click();
  await expect(page).toHaveURL(new RegExp(plan.station_ids[1] + "$"));
  const pane = page.getByRole("region", { name: "双收试验控制" });
  await expect(pane).toContainText("主动双收未启用");
  await expect(pane).toContainText("第 2 站");
  await expect(pane.getByRole("checkbox")).toHaveCount(0);
  await page.route("**/api/v1/iq/plans/*/stations?*", async (route) => {
    const response = await route.fetch();
    const data = await response.json();
    expect(data.items.map((s) => s.station_id)).toEqual([plan.station_ids[1]]);
    await route.fulfill({
      response,
      json: { ...data, available: true, reason: null },
    });
  });
  await page.reload();
  const consent = pane.getByLabel(/允许本轮 CH11/);
  await consent.check();
  await expect(
    pane.getByRole("button", { name: "核验双收设备" }),
  ).toBeEnabled();
  await page.reload();
  await expect(consent).not.toBeChecked();
  await expect(
    pane.getByRole("button", { name: "核验双收设备" }),
  ).toBeDisabled();
  await page.route("**/api/v1/access/me", async (route) => {
    const response = await route.fetch();
    await route.fulfill({
      response,
      json: { ...(await response.json()), local: 0 },
    });
  });
  await page.reload();
  await expect(pane).toContainText("第 2 站");
  await expect(consent).toHaveCount(0);
  await expect(pane.getByRole("button", { name: "核验双收设备" })).toHaveCount(
    0,
  );
  await page.goto(page.url().replace(plan.plan_version_id, randomUUID()));
  await expect(page.getByRole("alert")).toContainText("计划版本不符");
  await expect(pane).toHaveCount(0);
  expect(operations).toEqual([]);
});

test("主动单轮双收逐次确认发射，切站和过期清除许可，回执丢失不重发", async ({
  page,
}) => {
  test.setTimeout(120000);
  page.setDefaultTimeout(10000);
  const errors = [],
    writes = [],
    visits = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const plan = await publish(page);
  const id = plan.station_ids[0];
  const base = "**/api/v1/iq/";
  page.on("request", (r) => {
    if (!r.url().includes("/api/v1/iq/")) return;
    if (r.method() !== "GET") writes.push(r.url().split("/").at(-1));
    if (r.url().includes("/visit")) visits.push(r.url());
  });
  const run = {
    ...snapshot(),
    plan_version_id: plan.plan_version_id,
    station_id: id,
    created_at: Date.now(),
  };
  const timeout = {
    ...run,
    ...timeoutSnapshot(),
    run_id: "timeout",
    created_at: run.created_at - 60000,
  };
  let attempts = 0,
    started = 0;
  const calls = await playback(page);
  // The temporary Hub builds a real immutable plan but has no active adapter.
  // Only synthetic responses can arm this UI. No POST reaches any transmitter.
  await page.route(base + "plans/*/stations", async (route) => {
    const response = await route.fetch(),
      data = await response.json();
    expect(data).toMatchObject({
      available: false,
      readout: "anchor",
      slots_us: [2000, 4500],
    });
    await route.fulfill({
      response,
      json: { ...data, available: true, reason: null },
    });
  });
  await page.route(base + "stations/*/runs", (route) =>
    route.fulfill({
      json: { items: started === 2 ? [run, timeout] : [], next_cursor: null },
    }),
  );
  await page.route(base + "stations/*/prepare", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      plan_hash: plan.plan_hash,
      transmission_confirmed: true,
    });
    attempts++;
    return route.fulfill({
      json: {
        station_id: id,
        plan_hash: plan.plan_hash,
        confirmation_id: "approval-" + attempts,
        rounds: 1,
        bytes_per_round: 717824,
        expires_at: Date.now() + (attempts === 2 ? 900 : 60000),
        preflight: { ...preflight, experimental: attempts !== 1 },
      },
    });
  });
  await page.route(base + "stations/*/start", (route) => {
    expect(route.request().postDataJSON()).toEqual({
      plan_hash: plan.plan_hash,
      confirmation_id: "approval-" + attempts,
      position_confirmed: true,
      transmission_confirmed: true,
    });
    started++;
    if (started === 1)
      return route.fulfill({
        status: 503,
        json: { error: { message: "无回执" } },
      });
    return route.fulfill({
      status: 202,
      json: { run_id: run.run_id, state: "queued", version: 1 },
    });
  });
  await page.route(base + "runs/demo", (route) => route.fulfill({ json: run }));
  await page.route(base + "runs/timeout", (route) =>
    route.fulfill({ json: timeout }),
  );
  await page.route(base + "runs/demo/review", (route) => {
    expect(route.request().postDataJSON().decision).toBe("rejected");
    run.state = "rejected";
    run.version++;
    return route.fulfill({ json: run });
  });
  await page.setViewportSize({ width: 390, height: 845 });
  const summary = page
    .locator("details summary")
    .filter({ hasText: "2 路接收" })
    .first();
  await summary.click();
  const panel = page.getByRole("region", { name: "双收试验控制" });
  const station = page.getByLabel("IQ 站次");
  const authorize = panel.getByLabel(/允许本轮 CH11/);
  const arm = panel.getByRole("button", { name: "核验双收设备" });
  const go = panel.getByRole("button", { name: "确认发射并双收一次" });
  const location = panel.getByLabel(/已核对发射位置/);
  const consent = panel.getByLabel(/本轮在 CH11 发射/);
  const prepare = async () => {
    await expect(authorize).not.toBeChecked();
    await expect(arm).toBeDisabled();
    await authorize.check();
    await arm.click();
  };
  await expect(station).toHaveCount(1);
  await expect(panel).toContainText("数据时隙 2000、4500 μs");
  expect(writes).toEqual([]);
  await prepare();
  await expect(panel).toContainText("预检回执与本站计划或设备路径不符");
  await expect(go).toHaveCount(0);
  await prepare();
  await expect(panel).toContainText("发射核验已过期");
  await prepare();
  await expect(go).toBeDisabled();
  await location.check();
  await expect(go).toBeDisabled();
  await consent.check();
  await expect(go).toBeEnabled();
  await station.selectOption("2");
  await expect(panel).toContainText("第 2 站");
  await expect(go).toHaveCount(0);
  await expect(authorize).not.toBeChecked();
  await station.selectOption("1");
  await prepare();
  await expect(go).toBeDisabled();
  await summary.click();
  await expect(go).toBeHidden();
  await summary.click();
  await expect(authorize).not.toBeChecked();
  await expect(go).toHaveCount(0);
  const start = async () => {
    await prepare();
    await expect(consent).not.toBeChecked();
    await consent.check();
    await expect(go).toBeDisabled();
    await location.check();
    await go.click();
  };
  await start();
  await expect(panel).toContainText("发射启动结果未确认");
  await expect(arm).toHaveCount(0);
  await expect(go).toHaveCount(0);
  expect(started).toBe(1);
  await panel.getByRole("button", { name: "刷新站次" }).click();
  await start();
  await expect(panel).toContainText("同帧和样本对齐均未验证");
  await expect(panel).toContainText("触发回执已核对");
  await expect(panel.getByRole("region", { name: "发射结果" })).toHaveCount(0);
  await expect(panel.locator(".iqPlots")).toBeVisible();
  const lane = panel.getByLabel("接收路回放");
  await expect(lane.locator("option")).toHaveText(["R1 · C5", "R2 · S31"]);
  await lane.selectOption("2");
  await expect(panel).toContainText("CRC32 22222222");
  await expect(panel.getByRole("link", { name: /研究导出/ })).toHaveAttribute(
    "href",
    "/api/v1/iq/runs/demo/export?research=true",
  );
  await expect(panel.getByRole("button", { name: "通过本组" })).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "核验所选配置" })).toHaveCount(
    0,
  );
  await expect
    .poll(() => panel.evaluate((el) => el.scrollWidth - el.clientWidth))
    .toBeLessThanOrEqual(1);
  await panel.getByRole("button", { name: "拒收本组" }).click();
  await expect(panel).toContainText("已拒收");
  await panel.getByRole("button", { name: "刷新站次" }).click();
  await panel.getByLabel("本站录制").selectOption("timeout");
  await checkTimeout(panel);
  await expect(panel.getByRole("button", { name: "核验双收设备" })).toHaveCount(
    0,
  );
  expect(calls.slice(0, 2)).toEqual(["round_no=1&lane=1", "round_no=1&lane=2"]);
  expect(writes.filter((x) => x === "start")).toHaveLength(2);
  expect(writes.filter((x) => x === "review")).toHaveLength(1);
  expect(visits).toEqual([]);
  expect(errors).toEqual([]);
});
async function catalog(page, run) {
  const row = {
    run_id: run.run_id,
    package_id: "batch",
    state: "pending_review",
    readout: "anchor",
    project_name: "项目",
    job_name: "双收",
    task_name: "主动",
    ordinal: 1,
    plan_revision: 1,
    location_code: "U01 / U02",
    device_name: "C5 / S31",
    tx_device_name: "参考甲",
    created_at: Date.now(),
    center_hz: 2462000000,
    rounds: 1,
    valid_rounds: 1,
    profile: preflight.profile,
  };
  await page.route("**/api/v1/iq/records?*", (route) =>
    route.fulfill({
      json: {
        items: [row],
        total: 1,
        filters: { projects: [], jobs: [], tasks: [] },
      },
    }),
  );
  await page.route("**/api/v1/iq/runs/demo", (route) =>
    route.fulfill({ json: run }),
  );
  await page.goto("/");
  await page.getByRole("button", { name: "数据", exact: true }).click();
  await page.getByRole("button", { name: "IQ", exact: true }).click();
  const panel = page.getByRole("region", { name: "IQ 记录" });
  const item = panel.getByText("主动双收试验 · 参考甲 发射");
  await item.click();
  return { panel, item };
}
test("双收数据中心按接收路回放，残缺一段时只看保全路", async ({ page }) => {
  const run = snapshot(),
    calls = await playback(page);
  const { panel, item } = await catalog(page, run);
  const lane = panel.getByLabel("接收路回放");
  await expect(panel).toContainText("CRC32 11111111");
  await lane.selectOption("2");
  await expect(panel).toContainText("CRC32 22222222");
  await expect(panel.getByRole("link", { name: /研究导出/ })).toHaveAttribute(
    "href",
    "/api/v1/iq/runs/demo/export?research=true",
  );
  await expect(panel).not.toContainText("2 / 1 轮完整");
  await panel.getByRole("button", { name: "返回记录" }).click();
  await page.setViewportSize({ width: 320, height: 844 });
  Object.assign(run, timeoutSnapshot());
  await item.click();
  await checkTimeout(panel);
  await panel.getByRole("button", { name: "返回记录" }).click();
  run.transmission = { queued: 1, acked: 0, planned: 5, fault: "STOP" };
  run.segments[1].error = "串口短读";
  await item.click();
  await expect(panel).toContainText("发射已停止 · STOP");
  await expect(panel).toContainText("计划 5 帧（参考 1、标记 3、业务 1）");
  await expect(panel).toContainText("成功回调 0 次");
  await expect(panel).not.toContainText("发射超时");
  await expect(panel).toContainText("串口短读，此路不可回放");
  await expect(lane.locator("option")).toHaveText(["R2 · S31"]);
  await expect(panel).toContainText("CRC32 22222222");
  await expect(panel.getByRole("link", { name: /H5/ })).toHaveCount(0);
  expect(calls).toEqual([
    "round_no=1&lane=1",
    "round_no=1&lane=2",
    "round_no=1&lane=1",
    "round_no=1&lane=2",
  ]);
});

function proof(required = "same_event") {
  return {
    state: "verified",
    same_event_verified: true,
    required,
    can_start: false,
    can_accept: required === "same_event",
    orders: ["QI", "IQ"],
    targets: ["D1", "D2"],
    relative_fit_supported: true,
    alignment: {
      common_samples: 177000,
      fit: {
        offset_samples: -256.03,
        drift_ppm: 1.27,
        validation_residual_samples: 0.009,
      },
    },
  };
}
async function history(page, decode) {
  const plan = await publish(page, decode.required);
  const run = {
    ...snapshot(),
    decode,
    plan_version_id: plan.plan_version_id,
    station_id: plan.station_ids[0],
    created_at: Date.now(),
  };
  const calls = await playback(page, run),
    writes = [];
  page.on("request", (r) => {
    if (r.url().includes("/api/v1/iq/") && r.method() !== "GET")
      writes.push(r.url().split("/").at(-1));
  });
  await page.route("**/api/v1/iq/stations/*/runs", (r) =>
    r.fulfill({ json: { items: [run], next_cursor: null } }),
  );
  await page.route("**/api/v1/iq/runs/demo", (r) => r.fulfill({ json: run }));
  await page.setViewportSize({ width: 360, height: 820 });
  await page
    .locator("details summary")
    .filter({ hasText: "2 路接收" })
    .first()
    .click();
  const panel = page.getByRole("region", { name: "双收试验控制" });
  await expect(panel).toContainText("CRC32 11111111");
  return { panel, run, calls, writes };
}
test("双收解码失败后仅显式重试，按新版本人工审核，轮询保留所选接收路", async ({
  page,
}) => {
  test.setTimeout(120000);
  const { panel, run, writes, calls } = await history(page, {
    state: "failed",
    can_start: true,
    can_accept: false,
    required: "same_event",
    error: "目标帧未通过解码。",
  });
  const accept = panel.getByRole("button", { name: "通过本组" });
  const reject = panel.getByRole("button", { name: "拒收本组" });
  const evidence = panel.getByRole("region", { name: "独立解码" });
  await expect(evidence).toContainText("目标帧未通过解码");
  await expect(evidence).toContainText("不会重新发射");
  await expect(accept).toHaveCount(0);
  await expect(reject).toBeVisible();
  await panel.getByLabel("接收路回放").selectOption("2");
  await expect(panel).toContainText("CRC32 22222222");
  await page.route("**/api/v1/iq/runs/demo/decode", (r) => {
    expect(r.request().method()).toBe("POST");
    expect(r.request().headers()["if-match"]).toBe('"4"');
    expect(r.request().headers()["idempotency-key"]).toBeTruthy();
    expect(r.request().postDataJSON()).toEqual({});
    run.decode = {
      state: "running",
      required: "same_event",
      can_accept: false,
      can_start: false,
    };
    run.version++;
    return r.fulfill({ status: 202, json: {} });
  });
  await page.route("**/api/v1/iq/runs/demo/review", (r) => {
    expect(r.request().headers()["if-match"]).toBe('"6"');
    expect(r.request().postDataJSON()).toEqual({
      decision: "accepted",
      note: "复核目标帧",
    });
    run.version++;
    run.state = "accepted";
    run.decode.can_accept = false;
    return r.fulfill({ json: run });
  });
  expect(writes).toEqual([]);
  await evidence.getByRole("button", { name: "重试离线解码" }).click();
  await expect(evidence).toContainText("正在独立解码");
  await expect(accept).toHaveCount(0);
  await expect(reject).toHaveCount(0);
  run.decode = proof();
  run.version++;
  await expect(evidence).toContainText("已独立核对同一目标帧", {
    timeout: 8500,
  });
  await expect(evidence).toContainText("独立标记 V 残差 0.009 点");
  await expect(evidence).toContainText("漂移 1.27 ppm");
  await expect(evidence).toContainText("不能证明 ADC 同步采样");
  await expect(panel.getByLabel("接收路回放")).toHaveValue("2");
  await expect(panel.getByRole("region", { name: "已解码帧" })).toContainText(
    "起点 4000.00 µs",
  );
  await expect(panel).toContainText("IQ · CRC32 22222222");
  await expect(panel).not.toContainText("尚未离线解码");
  await expect
    .poll(() => panel.evaluate((e) => e.scrollWidth - e.clientWidth))
    .toBeLessThanOrEqual(1);
  expect(calls).toEqual([
    "round_no=1&lane=1",
    "round_no=1&lane=2",
    "round_no=1&lane=2",
  ]);
  await panel.getByLabel("审核批注").fill("复核目标帧");
  await accept.click();
  await expect(
    panel.getByRole("link", { name: "导出已通过的双路 IQ H5" }),
  ).toHaveAttribute("href", "/api/v1/iq/runs/demo/export");
  await expect(accept).toHaveCount(0);
  expect(writes).toEqual(["decode", "review"]);
});
test("样本对齐计划即使同帧和相对拟合均通过也不允许验收", async ({ page }) => {
  test.setTimeout(120000);
  const { panel, writes } = await history(page, proof("aligned"));
  await expect(panel).toContainText("要求样本对齐，目前不能通过审核");
  await expect(panel).toContainText("支持相对拟合");
  await expect(panel.getByRole("button", { name: "通过本组" })).toHaveCount(0);
  await expect(panel.getByRole("button", { name: "拒收本组" })).toBeVisible();
  expect(writes).toEqual([]);
});
test("数据中心离线解码回执不明时只能手动查询，切换记录清除旧状态", async ({
  page,
}) => {
  const run = snapshot();
  run.decode = {
    state: "ready",
    required: "same_event",
    can_start: true,
    can_accept: false,
  };
  await playback(page, run);
  const { panel, item } = await catalog(page, run);
  let posts = 0;
  await page.route("**/api/v1/iq/runs/demo/decode", (r) => {
    posts++;
    return r.fulfill({ status: 503, json: { error: { message: "服务离线" } } });
  });
  await panel.getByRole("button", { name: "开始离线解码" }).click();
  await expect(panel).toContainText("勿重复提交");
  await expect(panel.getByRole("button", { name: "开始离线解码" })).toHaveCount(
    0,
  );
  run.decode = {
    ...proof(),
    relative_fit_supported: false,
    alignment: { error: "标记 V 残差超限" },
  };
  run.version++;
  await panel.getByRole("button", { name: "刷新解码状态" }).click();
  await expect(panel).toContainText("相对拟合未通过");
  await expect(panel).toContainText("标记 V 残差超限");
  await expect(panel).toContainText("请在采集站次页复核");
  await expect(panel).not.toContainText("同帧和样本对齐均未验证");
  await panel.getByRole("button", { name: "返回记录" }).click();
  run.decode = {
    state: "unavailable",
    required: "same_event",
    can_start: false,
    can_accept: false,
  };
  await item.click();
  await expect(panel).toContainText("独立解码未启用");
  await expect(panel).not.toContainText("标记 V 残差超限");
  expect(posts).toBe(1);
});
test("非本机可查看双收验证进度，不能提交离线解码；触发异常时不沿用旧证明", async ({
  page,
}) => {
  await page.route("**/api/v1/access/me", async (r) => {
    const response = await r.fetch();
    return r.fulfill({
      response,
      json: { ...(await response.json()), local: 0 },
    });
  });
  const run = snapshot();
  run.decode = {
    state: "failed",
    required: "same_event",
    can_start: true,
    can_accept: false,
    error: "未识别业务帧",
  };
  const posts = [];
  page.on("request", (r) => {
    if (r.url().includes("/api/v1/iq/") && r.method() !== "GET")
      posts.push(r.url());
  });
  await playback(page, run);
  const { panel, item } = await catalog(page, run);
  await expect(panel).toContainText("未识别业务帧");
  await expect(panel).toContainText("仅 PC-A 本机管理入口");
  await expect(panel.getByRole("button", { name: /离线解码/ })).toHaveCount(0);
  await panel.getByRole("button", { name: "返回记录" }).click();
  run.decode = {
    state: "running",
    required: "same_event",
    can_start: false,
    can_accept: false,
  };
  run.version++;
  await item.click();
  await expect(panel).toContainText("正在独立解码");
  run.decode = {
    ...proof(),
    relative_fit_supported: false,
    alignment: { error: "MARKER_AMBIGUOUS_OR_WEAK" },
  };
  run.version++;
  await expect(panel).toContainText("标记帧的相关峰不唯一或强度不足", {
    timeout: 9000,
  });
  await expect(panel).toContainText("请在采集站次页复核");
  await panel.getByRole("button", { name: "返回记录" }).click();
  Object.assign(run, timeoutSnapshot());
  await item.click();
  await checkTimeout(panel);
  await expect(panel).not.toContainText("已独立核对同一目标帧");
  expect(posts).toEqual([]);
});
