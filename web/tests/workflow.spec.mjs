import { expect, test } from "@playwright/test";
import { existsSync } from "node:fs";
test("PC-A 项目、场景与点位", async ({ page }, info) => {
  const errors = [];
  page.on("pageerror", (err) => errors.push(err.message));
  page.on("response", (res) => {
    if (res.status() >= 400 && !res.url().endsWith("/access/me"))
      console.log(res.status(), res.url());
  });
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).click({ timeout: 6000 });
  await page.goto("/");
  await page.locator("input[type=password]").fill(process.env.LAB_TEST_CODE);
  await click("进入工作台");
  await click("新建项目");
  await page.getByLabel("项目名称").fill("静态信道测试");
  await page.getByPlaceholder("例如 教四 115").fill("教四 115");
  await click("创建项目");
  await page.getByLabel("场景说明").fill("空房，门窗关闭");
  const model = "../rooms/room01/CSI_Lab_Room_01.glb",
    file = page.locator("input[type=file]");
  if (existsSync(model)) await file.setInputFiles(model);
  else {
    await file.setInputFiles({
      name: "room.stl",
      mimeType: "application/octet-stream",
      buffer: Buffer.from(
        "solid floor\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 6.4 0 0\nvertex 0 12.3 0\nendloop\nendfacet\nendsolid floor\n",
      ),
    });
    await page.getByLabel("模型单位").selectOption("m");
  }
  const lengths = page.locator('input[min="0.00001"]');
  await lengths.nth(0).fill("6.4");
  await lengths.nth(1).fill("12.3");
  await page.getByLabel("方向核验依据").fill("北侧");
  await click("保存场景版本");
  const canvas = page.locator('.viewport[aria-busy="false"] canvas');
  await expect(canvas).toBeVisible();
  await expect(page.locator(".viewport .hint")).toHaveCount(0);
  await page.getByLabel("坐标22").fill("");
  await click("预览接收点列");
  await page.getByText("R001", { exact: true }).click();
  await page.getByLabel("预览点Z").fill("1.5");
  await expect(page.locator(".siteList .on")).toContainText("1.50");
  await click("保存 12 个接收点");
  await expect(page.getByText("已保存 12")).toBeVisible();
  await click("发射点");
  await click("单点");
  await click("俯视");
  await canvas.click();
  await expect(page.getByLabel("单点X")).not.toHaveValue("0");
  await click("预览发射点列");
  await click("保存 1 个发射点");
  await expect(page.getByText("已保存 13")).toBeVisible();
  await page.reload();
  await expect(page.getByText("已保存 13")).toBeVisible();
  await expect(canvas).toBeVisible();
  await expect(
    page.locator(".siteList").getByRole("button").filter({ hasText: "R001" }),
  ).toContainText("1.50");
  await page.screenshot({ path: info.outputPath("room.png") });
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  expect(errors).toEqual([]);
});
