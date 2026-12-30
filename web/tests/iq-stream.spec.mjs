import { test, expect } from "@playwright/test";
test.skip(!!process.env.LAB_TEST_CODE, "使用隔离本机的免登录入口");

function packet(index) {
  const first = index * 672;
  const data = Buffer.alloc(1376, index + 1);
  data.write("ESR2");
  data.writeUInt16LE(2, 4);
  data.writeUInt16LE(8, 6);
  data.writeUInt32LE(7, 8);
  data.writeUInt32LE(20_000_000, 12);
  data.writeBigUInt64LE(BigInt(first), 16);
  data.writeBigUInt64LE(BigInt(101 + Math.floor(first / 20)), 24);
  return data;
}

test("S31 离线长流回读区分缺口与未知末尾，只预览连续段", async ({ page }) => {
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  await page.goto("/#observe");
  await page.getByRole("link", { name: "IQ 回放" }).click();
  const panel = page
    .locator("details")
    .filter({ hasText: "S31 长流实验" })
    .first();
  await expect(panel).not.toHaveAttribute("open", "");
  await panel.locator("summary").first().click();
  await panel.getByLabel("数据来源").selectOption("packets");
  await panel.getByLabel("分量顺序").selectOption("QI");
  const input = panel.getByLabel("实验文件");
  const file = {
    name: "test.esr2",
    mimeType: "application/octet-stream",
    buffer: Buffer.concat([0, 3, 2, 2, 4].map(packet)),
  };
  await input.setInputFiles(file);
  const submit = panel.getByRole("button", { name: "核验文件" });
  await submit.click();
  await expect(panel.getByText("末尾未知")).toBeVisible();
  await expect(panel.getByText("已知缺失 672 点")).toBeVisible();
  await expect(panel.getByText(/从样本 1344 起的 2016 点/)).toBeVisible();
  await expect(panel.locator(".iqPlots canvas")).toHaveCount(3);
  await panel.getByText("缺口位置").click();
  await expect(panel.getByText("672 → 1344")).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect
    .poll(() => page.evaluate(() => document.documentElement.scrollWidth))
    .toBeLessThanOrEqual(390);
  await input.setInputFiles({ ...file, buffer: file.buffer.subarray(1) });
  await expect(panel.locator("canvas")).toHaveCount(0);
  await submit.click();
  await expect(panel.getByRole("alert")).toContainText("报文长度");
  expect(errors).toEqual([]);
});
