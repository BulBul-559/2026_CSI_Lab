import { expect, test } from "@playwright/test";
import { publish } from "./field-fixture.mjs";

test("手机集中复核拒收两组，重新确认一次连续补采两组", async ({ page }) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  test.setTimeout(90000);
  await page.setViewportSize({ width: 390, height: 844 });
  const { queue } = await publish(page, 1, true);
  const { queue_id } = await queue({ review: "visit", setup_note: "同一摆位" });
  const root = "/api/v1/queues/" + queue_id;
  const button = (name) => page.getByRole("button", { name, exact: true });
  const ready = button("现场环境已就绪");
  const start = button("确认并开始本站");
  const pick = page.getByLabel("勾选通过");
  let starts = 0;
  page.on("request", (req) => {
    if (req.method() === "POST" && req.url().endsWith(root + "/start"))
      starts++;
  });
  const collect = async () => {
    await expect(start).toBeDisabled();
    await button("核验本站设备").click();
    await ready.click();
    await start.click();
    await expect(pick).toHaveCount(2, { timeout: 30000 });
  };

  await page.goto("/#queue/" + queue_id);
  await collect();
  for (const left of [1, 0]) {
    await page
      .locator(".configuration article.review")
      .first()
      .getByRole("button", { name: "查看 Package" })
      .click();
    await page.getByLabel("拒收或修订原因").fill("异常跳变，重新采集");
    page.once("dialog", (dialog) => dialog.accept());
    await button("整组拒收").click();
    await expect(pick).toHaveCount(left);
  }
  await expect(page.getByText(/补采第 1、2 组.*连续采集/)).toBeVisible();
  await expect(ready).toHaveAttribute("aria-pressed", "false");
  expect(starts).toBe(1);

  await collect();
  const attempts = (await (await page.request.get(root + "/attempts")).json())
    .items;
  expect(attempts).toHaveLength(4);
  expect(new Set(attempts.map((a) => a.package_id)).size).toBe(4);
  expect(starts).toBe(2);
  await pick.first().check();
  await pick.last().check();
  await button("通过已选 2 组").click();
  await expect(page.locator(".console")).toContainText("2 / 2 组通过");
});
