import { publish } from "./field-fixture.mjs";
import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";

for (const [direction, title, ueCount, legs, stations] of [
  ["UL", "上行 UL", 2, ["UL:A", "UL:B"], 2],
  ["BOTH", "双向 DL + UL", 1, ["DL", "UL:B"], 3],
]) {
  test(title + " · 一个 Task 一个 BS，队列按站顺序分组", async ({ page }) => {
    test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
    test.setTimeout(100000);
    const errors = [];
    page.on("pageerror", (e) => errors.push(e.message));
    const click = async (name) =>
      page.getByRole("button", { name, exact: true }).click({ timeout: 12000 });
    await page.goto("/");
    await click("新建项目");
    await page.getByLabel("项目名称").fill(direction + "-" + randomUUID());
    await page.getByLabel("地点", { exact: true }).fill("工位");
    await page.getByLabel("空场景").check();
    await page.getByLabel("场景说明").fill("方向测试");
    await page.getByLabel("首个 Job 名称").fill(title);
    await click("创建项目");
    const job = await page.getByLabel("当前 Job").inputValue();
    const root = "/api/v1/jobs/" + job;
    for (const [path, prefix, n] of [
      ["tx-sites", "B", 2],
      ["locations", "U", 3],
    ]) {
      const res = await page.request.post(root + "/" + path, {
        headers: { "Idempotency-Key": randomUUID() },
        data: {
          items: Array.from({ length: n }, (_, i) => ({
            code: prefix + (i + 1),
            xyz_m: [i + 1, n, 1],
            reference: "天线中心",
          })),
        },
      });
      expect(res.ok(), await res.text()).toBeTruthy();
    }
    await page.reload();
    await expect(page.getByRole("button", { name: "已保存 3" })).toBeVisible();
    await click("采集计划");
    await click("锁定并进入采集计划");
    await expect(page.getByRole("button", { name: "下行 DL" })).toHaveAttribute(
      "aria-pressed",
      "true",
    );
    await click(title);
    const bs = page.getByLabel("BS 基站设备");
    await expect(bs.locator("option")).toHaveCount(2);
    await expect(bs).not.toContainText("S31");
    const ues = page.getByLabel(/^UE . 终端设备/);
    await expect(ues).toHaveCount(ueCount);
    if (direction === "UL") {
      await expect(ues.first()).toContainText("S31");
      const prev = await ues.first().inputValue();
      await ues.first().selectOption(await ues.last().inputValue());
      await expect(ues.last()).toHaveValue(prev);
    } else {
      await expect(ues.first()).not.toContainText("S31");
    }
    await click("下行 DL");
    await expect(ues).toHaveCount(2);
    await expect(bs).toContainText("S31");
    await click(title);
    await expect(ues).toHaveCount(ueCount);
    await click("保存任务组并规划站次");
    await expect(page.getByText("站次布置 · " + title)).toBeVisible();
    await click("预检所选任务");
    await expect(
      page.getByText(new RegExp("预计 2 个任务 · " + stations * 2 + " 站")),
    ).toBeVisible();
    await expect(
      page.getByText(new RegExp(stations * 4 + " 组录制")),
    ).toBeVisible();
    await click("生成 2 个任务草稿");
    await click("发布此计划");
    const tasks = (await (await page.request.get(root + "/tasks")).json())
      .items;
    expect(new Set(tasks.map((t) => t.tx_site_id)).size).toBe(2);
    for (const t of tasks) expect(t.radio.direction).toBe(direction);
    await expect(page.locator(".execution")).toContainText(
      "未到访 " + stations,
    );
    await click("开始现场采集");
    await expect(page).toHaveURL(/#queue\//);
    const queue = await (
      await page.request.get("/api/v1/queues/" + page.url().split("/").pop())
    ).json();
    expect(queue.visits.length).toBe(stations);
    for (const v of queue.visits) {
      expect(v.lines.map((l) => l.leg)).toEqual(legs);
      expect(new Set(v.lines.map((l) => l.station_id)).size).toBe(1);
    }
    await expect(
      page.getByText("0 / " + queue.groups + " 组通过"),
    ).toBeVisible();
    await click("返回");
    await page
      .locator(".visit")
      .last()
      .getByRole("button", { name: "进入采集" })
      .click();
    await expect(page).toHaveURL(/#queue\//);
    const one = await (
      await page.request.get("/api/v1/queues/" + page.url().split("/").pop())
    ).json();
    expect(one.visits).toHaveLength(1);
    expect(one.visits[0].lines[0].station_no).toBe(stations);
    await click("返回");
    await page.getByRole("link", { name: "采集覆盖" }).click();
    await click("选本页可补采格");
    await click("预览补采队列");
    await expect(page.locator(".selection")).toContainText(
      stations + " 次到访 · " + stations * 2 + " 组",
    );
    await expect(page.locator(".selection")).toContainText("上行 UL");
    await click("创建并查看队列");
    await expect(page).toHaveURL(/#queue\//);
    await expect(
      page.getByText("0 / " + queue.groups + " 组通过"),
    ).toBeVisible();
    expect(errors).toEqual([]);
  });
}

test("上行手机队列依次录两组，集中复核后切到下一站重新确认", async ({
  page,
}, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(90000);
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.setViewportSize({ width: 390, height: 844 });
  const { queue } = await publish(page, 2, false, 0, [], { direction: "UL" });
  const { queue_id } = await queue({ review: "visit" });
  const url = "/api/v1/queues/" + queue_id;
  const ready = page.getByRole("button", { name: "现场环境已就绪" });
  await page.goto("/#queue/" + queue_id);
  await ready.click();
  await expect(ready).toHaveAttribute("aria-pressed", "true", {
    timeout: 15000,
  });
  await page.screenshot({ path: info.outputPath("uplink-ready.png") });
  await page.getByRole("button", { name: "确认并开始本站" }).click();
  const marks = page.getByLabel("勾选通过");
  await expect(marks).toHaveCount(2, { timeout: 45000 });
  const q = await (await page.request.get(url)).json();
  expect(q.visits[0].lines.map((l) => l.leg)).toEqual(["UL:A", "UL:B"]);
  expect(q.visits[0].lines.map((l) => l.matched)).toEqual([100, 100]);
  await marks.nth(0).check();
  await marks.nth(1).check();
  await page.getByRole("button", { name: /通过已选 2 组/ }).click();
  await expect(page.getByText("2 / 4 组通过")).toBeVisible();
  await expect(ready).toHaveAttribute("aria-pressed", "false");
  expect(errors).toEqual([]);
});
