import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";
import { readFile } from "node:fs/promises";
test.skip(!!process.env.LAB_TEST_CODE, "试验模式下单独验证");
async function checkPairedTerminal(page, mode) {
  // Share the current project and Job with a second tab. Only downgrade
  // the displayed permission, leaving the isolated Hub and records intact.
  const phone = await page.context().newPage();
  try {
    await phone.setViewportSize({ width: 390, height: 844 });
    await phone.route("**/api/v1/access/me", async (route) => {
      const response = await route.fetch();
      await route.fulfill({
        response,
        json: { ...(await response.json()), local: 0 },
      });
    });
    await phone.goto("/");
    await phone.getByRole("button", { name: "采集计划", exact: true }).click();
    await phone
      .locator("details summary")
      .filter({ hasText: "路接收" })
      .first()
      .click();
    const station = phone.locator(".station");
    await expect(station.getByRole("note")).toContainText("PC-A 本机管理入口");
    await expect(
      phone.getByRole("button", { name: "查看台架计划" }),
    ).toHaveCount(0);
    if (mode === "bench") return;
    const grouped = mode === "grouped";
    await expect(
      station.getByRole("button", {
        name: grouped ? "核验所选配置" : "核验本站 IQ 设备",
      }),
    ).toBeDisabled();
    if (grouped) {
      await expect(station.getByLabel("审核方式")).toBeDisabled();
      await expect(
        station.getByRole("button", { name: "查看记录" }).first(),
      ).toBeEnabled();
    }
  } finally {
    await phone.close();
  }
}
async function checkBench(page, press) {
  const posts = [],
    lookups = [];
  page.on("request", (r) => {
    const url = new URL(r.url());
    if (!url.pathname.startsWith("/api/v1/iq/")) return;
    if (r.method() !== "GET") posts.push(url.pathname);
    if (url.pathname.endsWith("/bench")) lookups.push(url.search);
  });
  await page.getByLabel("每站轮数").fill("2");
  await page.getByLabel("同步要求").selectOption("aligned");
  await page.getByLabel("控制与回读").selectOption({ label: "无线桥接" });
  await press("S31 发 · 双 C5 收");
  await expect(page.getByText(/时隙重叠/)).toHaveCount(0);
  await expect(page.getByLabel("发射板 2")).toHaveCount(0);
  await expect(page.getByLabel("桥接板")).toHaveCount(0);
  const tx = await page.getByLabel("参考板").inputValue();
  await expect(
    page.getByLabel("参考板").locator("option:checked"),
  ).toContainText("S31");
  await expect(page.getByLabel("发射板 1")).toHaveValue(tx);
  for (const i of [1, 2]) {
    await expect(
      page.getByLabel("接收板 R" + i).locator("option:checked"),
    ).toContainText("C5");
    await expect(page.getByLabel("IQ8 采样档 R" + i)).toHaveValue(
      "c5-iq8-20m-179456",
    );
  }
  await expect(page.getByLabel("接收点 R2")).not.toHaveValue(
    await page.getByLabel("接收点 R1").inputValue(),
  );
  await press("添加时隙");
  await expect(page.getByLabel("发射板 2")).toHaveValue(tx);
  await expect(page.getByLabel("BS 2")).toHaveValue(
    await page.getByLabel("BS 1").inputValue(),
  );
  await page.getByLabel(/按点位顺序移动/).check();
  expect(posts).toEqual([]);
  expect(lookups).toEqual([]);
  const preview = page.waitForRequest("**/api/v1/iq/plans/preview");
  await press("预览 IQ 计划");
  const body = (await preview).postDataJSON();
  expect(body.stations).toHaveLength(2);
  expect(body.plan.sync).not.toHaveProperty("tx_origin");
  expect(body.plan).toMatchObject({
    center_hz: 2462000000,
    control_path: "wired",
    data_path: "wired",
    capture: { rounds: 1, interval: "after_drain", interval_us: 0 },
    sync: { method: "radio_ref", required: "same_event", leader: tx },
    tx_slots: [
      { device: tx, start_us: 2000, count: 1 },
      { device: tx, start_us: 4500, count: 1 },
    ],
  });
  const publish = page.waitForResponse("**/api/v1/iq/plans/publish");
  await press("发布 IQ 计划");
  const saved = await (await publish).json();
  await expect(page.getByText(/已发布 2 站的 IQ 计划/)).toBeVisible();
  await page.locator("details summary").filter({ hasText: "2 路接收" }).click();
  await expect(page.getByLabel("IQ 站次")).toBeVisible();
  await expect(page.getByText(/仅供离线使用/)).toBeVisible();
  expect(lookups).toEqual([]);

  await page.setViewportSize({ width: 390, height: 844 });
  await press("查看台架计划");
  const downloadButton = page.getByRole("button", { name: "导出台架计划" });
  await expect(downloadButton).toBeEnabled();
  const select = page.getByLabel("台架站次");
  await expect(select.locator("option")).toHaveCount(2);
  const reply = page.waitForResponse((r) =>
    r.url().endsWith("/bench?ordinal=2"),
  );
  await select.selectOption("2");
  const expected = (await (await reply).json()).document;
  const event = page.waitForEvent("download");
  await downloadButton.click();
  const file = await event;
  expect(file.suggestedFilename()).toMatch(/^iq-bench-[a-f0-9]{8}-2\.json$/);
  const exported = JSON.parse(await readFile(await file.path(), "utf8"));
  expect(exported).toEqual(expected);
  expect(exported.station).not.toHaveProperty("tx_model");
  expect(exported.station).not.toHaveProperty("rx_models");
  expect(exported.station).not.toHaveProperty("tx_origin");
  expect(exported.station.rx_lead_us).toBe(500);
  expect(exported.station).toMatchObject({
    schema_version: "iq-station/1",
    plan_version_id: saved.plan_version_id,
    station_id: saved.station_ids[1],
    plan_hash: saved.plan_hash,
    ordinal: 2,
    sample_count: 179456,
    slots_us: [2000, 4500],
    tx: { mac: "f00000000002" },
    rx: [{ mac: "f00000000000" }, { mac: "f00000000001" }],
    required: "same_event",
  });
  expect(lookups).toEqual(["?ordinal=1", "?ordinal=2"]);
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  // Changing back to an unavailable station must invalidate the previous file.
  await page.route("**/api/v1/iq/plans/*/bench?ordinal=1", (route) =>
    route.fulfill({
      json: {
        available: false,
        stations: 2,
        reason: "本站已跳过",
        document: null,
      },
    }),
  );
  await select.selectOption("1");
  await expect(page.locator(".bench").getByRole("alert")).toHaveText(
    "本站已跳过",
  );
  await expect(downloadButton).toBeDisabled();
  // A stale response can name the right plan and ordinal but carry a
  // different identity or digest. It must not re-enable download.
  for (const field of ["station_id", "plan_hash"]) {
    await page.route(
      "**/api/v1/iq/plans/*/bench?ordinal=2",
      async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        json.document.station[field] = "0".repeat(64);
        await route.fulfill({ response, json });
      },
      { times: 1 },
    );
    await select.selectOption("2");
    await expect(page.locator(".bench").getByRole("alert")).toContainText(
      "版本或站次不符",
    );
    await expect(downloadButton).toBeDisabled();
    await select.selectOption("1");
    await expect(page.locator(".bench").getByRole("alert")).toHaveText(
      "本站已跳过",
    );
  }
  expect(posts).toEqual([
    "/api/v1/iq/plans/preview",
    "/api/v1/iq/plans/publish",
  ]);
  await checkPairedTerminal(page, "bench");
  await page.setViewportSize({ width: 1280, height: 850 });
  await page.unroute("**/api/v1/iq/plans/*/bench?ordinal=1");
  await press("C5 发 · C5 和 S31 收");
  const mixedTx = await page.getByLabel("参考板").inputValue();
  await expect(
    page.getByLabel("参考板").locator("option:checked"),
  ).toContainText("C5");
  await expect(page.getByLabel("发射板 1")).toHaveValue(mixedTx);
  await expect(page.getByLabel("发射板 2")).toHaveCount(0);
  await expect(page.getByLabel("接收板 R1")).not.toHaveValue(mixedTx);
  await expect(page.getByLabel("IQ8 采样档 R1")).toHaveValue(
    "c5-iq8-20m-179456",
  );
  await expect(page.getByLabel("IQ8 采样档 R2")).toHaveValue(
    "s31-iq8-20m-179456",
  );
  await page.getByLabel("任务名称").fill("混合双收");
  await expect(page.getByLabel("S31 发射计时")).toHaveCount(0);
  await expect(
    page.getByText(/单轮台架自动按参考帧发送回调计时/),
  ).toBeVisible();
  const mixedPreview = page.waitForRequest("**/api/v1/iq/plans/preview");
  await press("预览 IQ 计划");
  expect((await mixedPreview).postDataJSON().plan.sync).not.toHaveProperty(
    "tx_origin",
  );
  await press("发布 IQ 计划");
  const mixed = page
    .locator("details")
    .filter({ has: page.locator("summary").filter({ hasText: "混合双收" }) })
    .first();
  await mixed.locator("summary").first().click();
  await mixed.getByRole("button", { name: "查看台架计划" }).click();
  await expect(mixed.locator(".bench")).toContainText("参考帧发送回调计时");
  await expect(mixed.locator(".bench")).toContainText("接收提前 100 μs");
  const downloadMixed = page.waitForEvent("download");
  await mixed.getByRole("button", { name: "导出台架计划" }).click();
  const mixedFile = await downloadMixed;
  const doc = JSON.parse(await readFile(await mixedFile.path(), "utf8"));
  expect(doc.station).toMatchObject({
    tx_model: "C5",
    rx_models: ["C5", "S31"],
    center_hz: 2462000000,
    tx_origin: "reference_callback",
    rx_lead_us: 100,
    sample_count: 179456,
    slots_us: [2000],
    tx: { mac: "f00000000000" },
    rx: [
      { role: "R1", mac: "f00000000001" },
      { role: "R2", mac: "f00000000002" },
    ],
  });
  // Existing mixed exports may use submission time. Model order belongs to
  // the station receiver list and must match the profile of each role.
  for (const reverse of [true, false]) {
    await mixed.getByRole("button", { name: "收起台架计划" }).click();
    await page.route(
      "**/api/v1/iq/plans/*/bench?ordinal=1",
      async (route) => {
        const response = await route.fetch();
        const json = await response.json();
        const station = json.document.station;
        delete station.tx_origin;
        station.rx_lead_us = 500;
        station.rx_models.reverse();
        if (reverse) station.rx.reverse();
        await route.fulfill({ response, json });
      },
      { times: 1 },
    );
    await mixed.getByRole("button", { name: "查看台架计划" }).click();
    const button = mixed.getByRole("button", { name: "导出台架计划" });
    if (reverse) {
      await expect(mixed.locator(".bench")).toContainText("参考帧发送提交计时");
      await expect(mixed.locator(".bench")).toContainText("接收提前 500 μs");
      await expect(button).toBeEnabled();
    } else {
      await expect(mixed.getByRole("alert")).toContainText("计时参数不符");
      await expect(button).toBeDisabled();
    }
  }
  expect(posts).toEqual([
    "/api/v1/iq/plans/preview",
    "/api/v1/iq/plans/publish",
    "/api/v1/iq/plans/preview",
    "/api/v1/iq/plans/publish",
  ]);
  await page.getByLabel("任务名称").fill("多轮排程");
  await page.getByLabel(/按点位顺序移动/).check();
  await page.getByLabel("每站轮数").fill("3");
  await page.getByLabel("最短轮间隔 (ms)").fill("300");
  await press("预览 IQ 计划");
  await press("发布 IQ 计划");
  const row = page
    .locator("details")
    .filter({ has: page.locator("summary").filter({ hasText: "多轮排程" }) })
    .first();
  await expect(row.locator("summary").first()).toBeVisible();
  const before = [...posts, ...lookups];
  await page.route(
    "**/api/v1/iq/plans/*/stations",
    async (route) => {
      const response = await route.fetch();
      const json = await response.json();
      json.items[0].required = false;
      json.items[1].skip_reason = "点位临时不可用";
      await route.fulfill({ response, json });
    },
    { times: 1 },
  );
  const stations = page.waitForResponse("**/api/v1/iq/plans/*/stations");
  await row.locator("summary").first().click();
  const { items } = await (await stations).json();
  expect(items).toHaveLength(2);
  const queue = row.getByRole("region", { name: "主动 IQ 排程" });
  const selector = queue.getByLabel("IQ 站次");
  const round = queue.getByLabel("站内轮次");
  const previous = queue.getByRole("button", { name: "上一轮" });
  const next = queue.getByRole("button", { name: "下一轮" });
  await expect(queue).toContainText("只读排程 · 2 站 × 3 轮");
  await expect(selector.locator("option:checked")).toContainText("可选");
  await expect(queue).not.toContainText("本站已跳过");
  await expect(queue).toContainText("相邻轮起点至少间隔 300 ms");
  await expect(queue).toContainText("全计划 4.11 MiB");
  await expect(queue).toContainText("s31-iq8-20m-179456");
  await expect(queue).toContainText("c5-iq8-20m-179456");
  await expect(queue).toContainText("179456 对 · 8.9728 ms");
  await expect(queue).toContainText(items[0].rx[0].code);
  await expect(queue).toContainText("2000–3000 μs");
  await expect(previous).toBeDisabled();
  await expect(row.getByRole("button")).toHaveCount(2);
  await round.fill("3");
  await round.blur();
  await next.click();
  await expect(selector).toHaveValue("2");
  await expect(round).toHaveValue("1");
  await expect(queue).toContainText("浏览位置 4 / 6");
  await expect(queue).toContainText("本站已跳过 · 点位临时不可用");
  await expect(queue).toContainText(items[1].rx[0].code);
  await previous.click();
  await expect(selector).toHaveValue("1");
  await expect(round).toHaveValue("3");
  await selector.selectOption("2");
  await expect(round).toHaveValue("1");
  await round.fill("4");
  await round.blur();
  await expect(round).toHaveValue("1");
  await next.click();
  await next.click();
  await expect(next).toBeDisabled();
  await expect(queue).toContainText("浏览位置 6 / 6");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(() =>
      selector.evaluate(
        (el) => el.parentElement.clientHeight - el.offsetHeight,
      ),
    )
    .toBeLessThanOrEqual(1);
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  expect([...posts, ...lookups]).toEqual(before);
}
test("IQ8 分量顺序、CRC、波形和 H5", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto("/#observe");
  await page.getByRole("link", { name: "IQ 回放" }).click();
  await page.getByLabel("IQ8 文件").setInputFiles({
    name: "test.bin",
    mimeType: "application/octet-stream",
    buffer: Buffer.alloc(4096, 1),
  });
  const preview = page.getByRole("button", { name: "分析波形" });
  await expect(preview).toBeDisabled();
  await page.getByLabel("分量顺序").selectOption("IQ");
  await page.getByLabel("期望 CRC32").fill("deadbeef");
  await preview.click();
  await expect(page.getByRole("alert")).toContainText("CRC32");
  await page.getByLabel("期望 CRC32").fill("");
  await preview.click();
  await expect(page.getByText(/2,048 个复采样点/)).toBeVisible();
  await expect(page.locator(".iqPlots canvas")).toHaveCount(3);
  for (const width of [390, 1280]) {
    await page.setViewportSize({ width, height: 850 });
    await expect
      .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
      .toBeLessThanOrEqual(width);
    await expect
      .poll(() =>
        page.locator(".iqPlots canvas").evaluateAll((cs) =>
          cs.every(
            (c) =>
              c.width > 100 &&
              c
                .getContext("2d")
                .getImageData(0, 0, c.width, c.height)
                .data.some((v) => v > 0),
          ),
        ),
      )
      .toBeTruthy();
  }
  const downloaded = page.waitForEvent("download");
  await page.getByText("导出 IQ H5").click();
  expect((await downloaded).suggestedFilename()).toMatch(
    /^iq-[a-f0-9]{8}\.h5$/,
  );
  await page.getByLabel("分量顺序").selectOption("QI");
  await expect(page.locator(".iqPlots")).toHaveCount(0);
  expect(errors).toEqual([]);
});
async function setup(page) {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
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
  return { add, point, lock, press, errors };
}
test("独立 IQ Job 无 BS 监听与多时隙预览", async ({ page }) => {
  test.setTimeout(120000);
  const { add, point, lock, press, errors } = await setup(page);
  await add("listen");
  await point("UE 终端点", 1);
  await lock();
  await expect(page.getByLabel("S31 发射计时")).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "S31 发 · 双 C5 收" }),
  ).toHaveCount(0);
  await expect(
    page.getByRole("button", { name: "C5 发 · C5 和 S31 收" }),
  ).toHaveCount(0);
  const simulated = process.env.LAB_TEST_IQ === "1";
  if (simulated) {
    const board = page.getByLabel("接收板 R1");
    const id = await board
      .locator("option")
      .filter({ hasText: "S31" })
      .first()
      .getAttribute("value");
    await board.selectOption(id);
    await page.getByLabel("静默范围").selectOption("window");
    await page.getByLabel("每站轮数").fill("2");
  }
  await press("预览 IQ 计划");
  await expect(page.getByText("发布 IQ 计划", { exact: true })).toBeVisible();
  await press("发布 IQ 计划");
  await expect(page.getByText(/已发布 1 站的 IQ 计划/)).toBeVisible();
  await page
    .locator("details summary")
    .filter({ hasText: "路接收" })
    .first()
    .click();
  await expect(page.getByLabel("IQ 站次")).toBeVisible();
  await expect(page.getByText("确认并开始 IQ 接收")).toHaveCount(0);
  if (!simulated)
    await expect(page.getByText(/未配置本机有线 IQ/)).toBeVisible();
  else {
    await checkPairedTerminal(page, "single");
    await page.setViewportSize({ width: 390, height: 844 });
    let starts = 0;
    page.on("request", (r) => {
      if (r.url().endsWith("/start")) starts++;
    });
    for (const retry of [false, true]) {
      await press(retry ? "核验设备并准备补采" : "核验本站 IQ 设备");
      await expect(
        page.getByRole("button", { name: "确认并开始 IQ 接收" }),
      ).toBeDisabled();
      await page.getByLabel("已核对本站位置与接线").check();
      await press("确认并开始 IQ 接收");
      await expect(page.locator(".station .iqPlots")).toBeVisible({
        timeout: 15000,
      });
      await page.getByLabel("波形回放").selectOption("2");
      await expect(page.locator(".station .iqPlots")).toBeVisible();
      if (!retry) await page.getByLabel("审核批注").fill("模拟位置变化");
      await press(retry ? "通过本组" : "拒收本组");
      await expect(page.locator(".station strong[role=status]")).toHaveText(
        retry ? "已通过" : "已拒收",
      );
    }
    const download = page.waitForEvent("download");
    await page.getByText("下载 IQ H5").click();
    expect((await download).suggestedFilename()).toMatch(/\.h5$/);
    await page.getByLabel("本站录制").selectOption({ index: 1 });
    await expect(page.getByText(/审核批注 · 模拟位置变化/)).toBeVisible();
    expect(starts).toBe(2);
    await page.setViewportSize({ width: 1280, height: 850 });
    for (const name of ["同站二", "同站三"]) {
      await page.getByLabel("任务名称").fill(name);
      await page.getByLabel("每站轮数").fill(name === "同站二" ? "1" : "3");
      await page.getByLabel("接收板 R1").selectOption({
        label: await page
          .getByLabel("接收板 R1")
          .locator("option")
          .filter({ hasText: "S31" })
          .first()
          .innerText(),
      });
      await page.getByLabel("静默范围").selectOption("window");
      await press("预览 IQ 计划");
      await press("发布 IQ 计划");
      await expect(
        page.locator("details summary").filter({ hasText: name }),
      ).toBeVisible();
    }
    await checkPairedTerminal(page, "grouped");
    const panel = page
      .locator("details")
      .filter({ has: page.locator("summary").filter({ hasText: "同站三" }) })
      .first();
    await panel.locator("summary").first().click();
    await expect(panel.getByText("本站联合采集")).toBeVisible();
    await panel.getByLabel("审核方式").selectOption("batch");
    await panel.getByText("核验所选配置").click();
    await panel.getByLabel("已确认同站位置与采集范围").check();
    await panel.getByRole("button", { name: "开始本站 2 组" }).click();
    await expect(panel.getByText("复核本组")).toHaveCount(2, {
      timeout: 15000,
    });
    expect(starts).toBe(3);
  }
  await add("scheduled");
  await point("UE 终端点", 1);
  await point("UE 终端点", 3, 2);
  await point("UE 终端点", 4, 3);
  await press("BS 基站点");
  await point("BS 基站点", 2);
  await point("BS 基站点", 5, 2);
  await lock();
  await press("添加时隙");
  const multiPreview = page.waitForRequest("**/api/v1/iq/plans/preview");
  await press("预览 IQ 计划");
  expect((await multiPreview).postDataJSON().plan.sync).not.toHaveProperty(
    "tx_origin",
  );
  await expect(page.getByLabel("采样时间轴")).toBeVisible();
  await page.getByLabel("开始", { exact: true }).last().fill("2500");
  await expect(page.getByText("发布 IQ 计划", { exact: true })).toHaveCount(0);
  await press("预览 IQ 计划");
  await expect(page.getByText(/时隙重叠/)).toBeVisible();
  await checkBench(page, press);
  if (simulated) {
    await press("数据");
    await press("IQ");
    const catalog = page.locator(".iq-catalog");
    await catalog
      .getByPlaceholder("点位、设备、批注或编号")
      .fill("模拟位置变化");
    await catalog.getByRole("button", { name: "搜索" }).click();
    await expect(catalog.locator(".entry")).toHaveCount(1);
    await catalog.locator(".entry").first().click();
    await expect(catalog.locator(".iqPlots")).toBeVisible();
    await expect(catalog.getByText("仅供研究的 H5")).toBeVisible();
  }
  expect(errors).toEqual([]);
});

test("S31 双 C5 显式参考回调计时，配置不兼容时禁止预览，站次回执不得套用旧计划", async ({
  page,
}) => {
  test.setTimeout(120000);
  const { add, point, lock, press, errors } = await setup(page);
  await add("scheduled");
  await point("UE 终端点", 1);
  await point("UE 终端点", 3, 2);
  await press("BS 基站点");
  await point("BS 基站点", 2);
  await point("BS 基站点", 4, 2);
  await lock();
  const posts = [];
  page.on("request", (r) => {
    if (r.method() !== "GET" && r.url().includes("/api/v1/iq/"))
      posts.push(r.url().split("/").at(-1));
  });
  await press("S31 发 · 双 C5 收");
  const timing = page.getByLabel("S31 发射计时");
  const preview = page.getByRole("button", { name: "预览 IQ 计划" });
  await expect(timing.locator("option:checked")).toHaveText("参考帧发送提交");
  await timing.selectOption({ label: "参考帧发送回调" });
  await expect(page.getByText(/抵消发送等待时间/)).toBeVisible();
  await press("添加时隙");
  const tx = await page.getByLabel("参考板").inputValue();
  const c5 = await page.getByLabel("接收板 R1").inputValue();
  const second = await page.getByLabel("接收板 R2").inputValue();
  await expect(preview).toBeEnabled();
  const invalid = async (reason) => {
    await expect(preview).toBeDisabled();
    await expect(page.getByRole("alert")).toContainText(reason);
    await expect(timing.locator("option:checked")).toHaveText("参考帧发送回调");
  };
  await page.getByLabel("每站轮数").fill("2");
  await invalid("单轮");
  await page.getByLabel("每站轮数").fill("1");
  await page.getByLabel("最短轮间隔 (ms)").fill("1");
  await invalid("最短轮间隔");
  await page.getByLabel("最短轮间隔 (ms)").fill("0");
  await page.getByLabel("中心频率").selectOption("2412000000");
  await invalid("CH11");
  await page.getByLabel("中心频率").selectOption("2462000000");
  await page.getByLabel("控制与回读").selectOption({ label: "无线桥接" });
  await invalid("有线");
  await page.getByLabel("控制与回读").selectOption({ label: "有线" });
  await page.getByLabel("参考板").selectOption(c5);
  await invalid("参考板");
  await page.getByLabel("参考板").selectOption(tx);
  await page.getByLabel("接收板 R2").selectOption(c5);
  await invalid("两块不同的 C5");
  await page.getByLabel("接收板 R2").selectOption(second);
  await page.getByLabel("IQ8 采样档 R2").selectOption("c5-iq8-20m-179456");
  await page.getByLabel("发射板 2").selectOption(c5);
  await invalid("同一 BS");
  await page.getByLabel("发射板 2").selectOption(tx);
  await page.getByLabel("BS 2").selectOption({ index: 1 });
  await invalid("同一 BS");
  await page.getByLabel("BS 2").selectOption({ index: 0 });
  await page.getByLabel("帧数", { exact: true }).last().fill("2");
  await invalid("每时隙 1 帧");
  await page.getByLabel("帧数", { exact: true }).last().fill("1");
  await page.getByLabel("开始", { exact: true }).last().fill("4200");
  await invalid("标记帧");
  await page.getByLabel("开始", { exact: true }).last().fill("4500");
  await press("添加时隙");
  await invalid("1 至 2 个时隙");
  await page.getByRole("button", { name: "移除时隙" }).last().click();
  await expect(preview).toBeEnabled();
  expect(posts).toEqual([]);
  await page.setViewportSize({ width: 390, height: 844 });
  const request = page.waitForRequest("**/api/v1/iq/plans/preview");
  await preview.click();
  expect((await request).postDataJSON().plan.sync).toEqual({
    leader: tx,
    method: "radio_ref",
    required: "same_event",
    tx_origin: "reference_callback",
  });
  await expect(
    page.getByText("S31 参考帧发送回调计时 · 双 C5 接收提前 100 μs"),
  ).toBeVisible();
  const publish = page.waitForResponse("**/api/v1/iq/plans/publish");
  await press("发布 IQ 计划");
  const reply = await publish;
  expect(reply.request().postDataJSON().plan.sync.tx_origin).toBe(
    "reference_callback",
  );
  const plan = await reply.json();
  expect(plan.station_ids).toHaveLength(1);
  await page
    .locator("details summary")
    .filter({ hasText: "2 路接收" })
    .first()
    .click();
  const bench = page.locator(".bench");
  await expect(
    page.getByText("S31 参考帧发送回调计时 · 接收提前 100 μs", { exact: true }),
  ).toBeVisible();
  await press("查看台架计划");
  const download = page.getByRole("button", { name: "导出台架计划" });
  await expect(download).toBeEnabled();
  const event = page.waitForEvent("download");
  await download.click();
  const doc = JSON.parse(await readFile(await (await event).path(), "utf8"));
  expect(doc.station).toMatchObject({
    tx_model: "S31",
    rx_models: ["C5", "C5"],
    tx_origin: "reference_callback",
    rx_lead_us: 100,
    station_id: plan.station_ids[0],
    center_hz: 2462000000,
    sample_count: 179456,
    slots_us: [2000, 4500],
  });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  for (const corrupted of [
    { tx_origin: undefined },
    { rx_lead_us: 500 },
    { tx_model: undefined },
    { rx_models: undefined },
    { tx_model: "C5", rx_models: ["C5", "S31"] },
    {
      tx_model: undefined,
      rx_models: undefined,
      tx_origin: undefined,
      rx_lead_us: 500,
    },
  ]) {
    await press("收起台架计划");
    await page.route(
      "**/api/v1/iq/plans/*/bench?ordinal=1",
      (r) =>
        r.fulfill({
          json: {
            available: true,
            stations: 1,
            document: { ...doc, station: { ...doc.station, ...corrupted } },
          },
        }),
      { times: 1 },
    );
    await press("查看台架计划");
    await expect(bench.getByRole("alert")).toContainText("计时参数不符");
    await expect(download).toBeDisabled();
  }
  await press("C5 发 · C5 和 S31 收");
  await expect(timing).toHaveCount(0);
  const requestMixed = page.waitForRequest("**/api/v1/iq/plans/preview");
  await preview.click();
  expect((await requestMixed).postDataJSON().plan.sync).not.toHaveProperty(
    "tx_origin",
  );
  expect(posts).toEqual(["preview", "publish", "preview"]);
  expect(errors).toEqual([]);
});
