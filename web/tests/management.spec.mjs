import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";

test("统一建档、锁定、追加 BS、管理任务与整组回收预检", async ({
  page,
}, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(90000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("console", (m) => {
    if (
      m.type() === "error" &&
      /TypeError|undefined|render function/.test(m.text())
    )
      errors.push(m.text());
  });
  const button = (name, where = page) =>
    where.getByRole("button", { name, exact: true });
  const click = (name, where) => button(name, where).click({ timeout: 7500 });
  const drawer = page.getByRole("dialog", { name: "数据管理" }),
    record = drawer.locator("article.record"),
    edit = page.getByRole("dialog", { name: "修改记录" }),
    warning = page.getByRole("alertdialog");
  const rename = async (old, label, next) => {
    await click("编辑", record.filter({ hasText: old }));
    await edit.getByLabel(label).fill(next);
    await click("保存修改", edit);
    await expect(record.filter({ hasText: next })).toHaveCount(1);
  };
  const project = "管理回归-" + randomUUID().slice(0, 6);
  await page.goto("/");
  await click("新建项目");
  await page.getByLabel("项目名称").fill(project);
  await page.getByLabel("地点", { exact: true }).fill("教四 115");
  await page.getByLabel("空场景").check();
  await expect(page.locator("input[type=file]")).toBeDisabled();
  await page.getByLabel("场景说明").fill("空房");
  await page.getByLabel("首个 Job 名称").fill("待调整的规划");
  await click("创建项目");
  const job = await page.getByLabel("当前 Job").inputValue();
  const root = "/api/v1/jobs/" + job;
  for (const [path, prefix, n] of [
    ["tx-sites", "T", 3],
    ["locations", "R", 7],
  ]) {
    const items = Array.from({ length: n }, (_, i) => ({
      code: prefix + "00" + (i + 1),
      xyz_m: [i + 1, n, 1],
      reference: "天线中心",
    }));
    const res = await page.request.post(root + "/" + path, {
      headers: { "Idempotency-Key": randomUUID() },
      data: { items },
    });
    expect(res.ok(), await res.text()).toBeTruthy();
  }
  await page.reload();
  await expect(button("已保存 7")).toBeVisible();
  await click("管理 Job");
  await rename("待调整的规划", "Job名称", "三点对照");
  await click("关闭管理");
  await expect(page.getByLabel("当前 Job")).toContainText("三点对照");
  await click("数据集");
  await expect(page.getByLabel("数据集名称")).toBeVisible();
  await click("采集计划");
  await click("锁定并进入采集计划");
  const planning = page.locator(".planning");
  for (const name of [/T002/, /T003/])
    await planning.getByRole("checkbox", { name }).uncheck();
  await click("保存任务组并规划站次");
  await click("预检所选任务");
  await click("生成 1 个任务草稿");
  await click("修改任务参数");
  const settings = page.getByRole("dialog", { name: "修改任务参数" });
  await settings.getByLabel("每站有效包数").fill("216");
  await click("保存任务参数", settings);
  await expect(settings).toHaveCount(0);
  await click("新增任务");
  await planning.getByRole("checkbox", { name: /T002/ }).check();
  await click("添加到任务选择");
  await expect(planning.getByRole("checkbox", { name: /T002/ })).toBeChecked();
  await click("预检所选任务");
  await click("生成 1 个任务草稿");
  await expect(planning.locator("button.task")).toHaveCount(3);
  const tasks = (await (await page.request.get(root + "/tasks")).json()).items;
  expect(tasks.map((t) => t.capture.target_count)).toContain(216);
  await click("管理任务与记录");
  await expect(record).toHaveCount(2);
  for (const level of [
    "Job",
    "Task",
    "Package",
    "Item",
    "Task",
    "Package",
    "Task",
  ]) {
    await click(level, drawer);
    await expect(drawer.locator(".rows")).toHaveAttribute("aria-busy", "false");
  }
  await expect(record).toHaveCount(2);
  // Hold one Package response until the Item and Task requests have both finished.
  const packageRows = /\/api\/v1\/manage\/packages\?/;
  let release;
  const wait = new Promise((resolve) => (release = resolve));
  await page.route(
    packageRows,
    async (route) => {
      await wait;
      await route.continue();
    },
    { times: 1 },
  );
  const started = page.waitForRequest(packageRows);
  const late = page.waitForResponse(packageRows);
  await click("Package", drawer);
  await started;
  try {
    await expect(record.first()).toHaveJSProperty("inert", true);
    await click("Item", drawer);
    await expect(drawer.locator(".rows")).toHaveAttribute("aria-busy", "false");
    await click("Task", drawer);
    await expect(record).toHaveCount(2);
    await expect(record.first()).toHaveJSProperty("inert", false);
  } finally {
    release();
  }
  await (await late).finished();
  await expect(record).toHaveCount(2);
  await expect(record.first()).toContainText("CH ");
  await rename("T001", "Task名称", "近端复测");
  await page.screenshot({ path: info.outputPath("tasks.png") });
  await click("打开", record.filter({ hasText: "近端复测" }));
  await expect(planning.locator("button.task.on")).toContainText("近端复测");
  await click("管理任务与记录");
  await click("回收", record.filter({ hasText: "T002" }));
  await expect(warning).toContainText("1 个 Task");
  await expect(button("取消", warning)).toBeFocused();
  await warning.getByLabel("回收原因").fill("计划调整");
  await click("确认回收", warning);
  await expect(record).toHaveCount(1);
  await click("完整页面", drawer);
  await click("回收站", drawer);
  const batch = drawer
    .locator(".bin article")
    .filter({ hasText: "计划调整" })
    .first();
  await expect(batch).toContainText("T002");
  await click("长期保留", batch);
  await expect(batch).toContainText("取消长期保留");
  await click("恢复整批", batch);
  await expect(batch).toHaveCount(0);
  await click("层级", drawer);
  await expect(record).toHaveCount(2);
  const restored = record.filter({ hasText: "T002" });
  await click("保护", restored);
  await page.getByLabel("保护原因").fill("研究留存");
  await click("确认保护");
  await expect(restored).toContainText("研究留存");
  await click("回收", restored);
  await expect(warning).toContainText("研究留存");
  await expect(button("确认回收", warning)).toBeDisabled();
  await click("取消", warning);
  await click("解除保护", restored);
  await click("确认解除");
  await expect(restored).not.toContainText("研究留存");
  await click("关闭管理");
  await expect(planning).toContainText("近端复测");
  await click("点位规划");
  await expect(page.getByText(/点位已锁定/)).toBeVisible();
  await expect(button("网格")).toHaveCount(0);
  await click("项目");
  await click("项目管理");
  await drawer.getByLabel("搜索记录").fill(project);
  await expect(record).toHaveCount(1);
  await rename(project, "项目名称", project + " 修订" + "复测".repeat(23));
  await click("1 Job", record);
  await expect(record).toContainText("三点对照");
  await page.setViewportSize({ width: 375, height: 812 });
  await click("回收", record);
  await expect(warning).toContainText("7 个 UE 终端点");
  await expect(warning).toContainText("3 个 BS 基站点");
  await expect(button("取消", warning)).toBeFocused();
  await click("取消", warning);
  await page.screenshot({ path: info.outputPath("phone-manage.png") });
  expect(
    await drawer.evaluate((n) => n.scrollWidth - n.clientWidth),
  ).toBeLessThanOrEqual(1);
  await click("回收", record);
  await warning.getByLabel("回收原因").fill("计划调整");
  await click("确认回收", warning);
  await expect(record).toHaveCount(0);
  await click("完整页面", drawer);
  await click("回收站", drawer);
  await click("恢复整批", drawer.locator(".bin article").first());
  await expect(
    drawer.locator(".bin article").filter({ hasText: "三点对照" }),
  ).toHaveCount(0);
  await click("层级", drawer);
  await click("项目", drawer);
  await drawer.getByLabel("搜索记录").fill(project);
  await expect(record).toHaveCount(1);
  await click("回收", record);
  await warning.getByLabel("回收原因").fill("计划调整");
  await click("确认回收", warning);
  await expect(record).toHaveCount(0);
  await click("关闭管理");
  await page.setViewportSize({ width: 345, height: 780 });
  expect(
    await page.evaluate(() => document.documentElement.scrollWidth),
  ).toBeLessThanOrEqual(345);
  expect(errors).toEqual([]);
});
