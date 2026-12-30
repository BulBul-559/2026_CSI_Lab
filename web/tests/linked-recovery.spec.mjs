import { expect, test } from "@playwright/test";
import { publish } from "./field-fixture.mjs";

test("关联队列的两个 Package 逐个回收时保留后端阻止提示，恢复后覆盖数还原", async ({
  page,
}, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(90000);
  const errors = [],
    reviews = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const { name, queue, tasks } = await publish(page, 1, false, 0, [], {
    direction: "UL",
  });
  const { queue_id } = await queue({ review: "visit" });
  const reviewPath = "/api/v1/queues/" + queue_id + "/reviews";
  page.on("request", (r) => {
    if (r.method() === "POST" && new URL(r.url()).pathname === reviewPath)
      reviews.push(r.postDataJSON().selected.length);
  });
  async function completed() {
    const res = await page.request.get(
      "/api/v1/coverage?task_id=" + tasks[0].task_id,
    );
    expect(res.ok()).toBeTruthy();
    return (await res.json()).completed;
  }
  const button = (name, where = page) =>
    where.getByRole("button", { name, exact: true });
  await page.goto("/#queue/" + queue_id);
  await page.getByRole("button", { name: "现场环境已就绪" }).click();
  await button("确认并开始本站").click();
  const picks = page.getByLabel("勾选通过");
  await expect(picks).toHaveCount(2, { timeout: 30000 });
  await picks.first().check();
  await picks.last().check();
  await button("通过已选 2 组").click();
  await expect(page.locator(".console")).toContainText("已完成");
  expect(reviews).toEqual([2]);
  expect(await completed()).toBe(1);

  await page.evaluate(() => localStorage.removeItem("csiProject"));
  await page.goto("/");
  await page.locator(".project").filter({ hasText: name }).click();
  await button("管理 Job").click();
  const drawer = page.getByRole("dialog", { name: "数据管理" });
  await button("2 Package", drawer).click();
  const records = drawer.locator("article.record");
  await expect(records).toHaveCount(2);
  const warning = page.getByRole("alertdialog");
  await button("回收", records.first()).click();
  await expect(warning).toContainText("1 个队列快照");
  await expect(warning).toContainText("1 个 Package");
  await warning.getByLabel("回收原因").fill("关联回收回归");
  await button("确认回收", warning).click();
  await expect(records).toHaveCount(1);
  expect(await completed()).toBe(0);
  await page.setViewportSize({ width: 390, height: 844 });
  await button("回收", records).click();
  await expect(warning).toContainText("有关联记录已回收，请先恢复批次");
  await expect(button("确认回收", warning)).toBeDisabled();
  await page.screenshot({ path: info.outputPath("linked-impact.png") });
  await button("取消", warning).click();
  await button("完整页面", drawer).click();
  await button("回收站", drawer).click();
  const batch = drawer.locator(".bin article").filter({ hasText: name });
  await button("恢复整批", batch).click();
  await expect(batch).toHaveCount(0);
  await button("层级", drawer).click();
  await expect(records).toHaveCount(2);
  expect(await completed()).toBe(1);
  expect(errors).toEqual([]);
});
