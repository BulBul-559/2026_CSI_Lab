import { test, expect } from "@playwright/test";
import { randomUUID } from "node:crypto";

test("新建与复制 Job 共用项目模型且收发点位独立", async ({ page }, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "主工作流单独使用一次性引导码");
  test.setTimeout(100000);
  const errors = [],
    uploads = [],
    models = [];
  page.on("pageerror", (e) => errors.push(e.message));
  page.on("response", (response) => {
    const path = new URL(response.url()).pathname;
    if (path === "/api/v1/assets" && response.request().method() === "POST")
      uploads.push(response.status());
    if (path.startsWith("/api/v1/assets/") && path.endsWith("/content"))
      models.push(path);
  });
  const click = (name) =>
    page.getByRole("button", { name, exact: true }).click({ timeout: 9000 });
  const job = page.getByLabel("当前 Job");
  const canvas = page.locator('.viewport[aria-busy="false"] canvas');
  const rows = page.locator(".siteList .item");
  const get = async (path) => {
    const res = await page.request.get("/api/v1/" + path);
    expect(res.ok()).toBeTruthy();
    return res.json();
  };
  async function addJob(name, copy) {
    await click("新建 Job");
    const dialog = page.locator("form.dialog");
    await expect(dialog).toContainText("已关联项目模型");
    await expect(dialog.locator('input[type="file"]')).toHaveCount(0);
    await dialog.getByLabel("Job 名称").fill(name);
    const option = dialog.getByRole("checkbox", { name: /复制「Job 01」/ });
    await expect(option).not.toBeChecked();
    if (copy) await option.check();
    await click("创建并布点");
    await expect(job.locator("option:checked")).toHaveText(name);
    await expect(canvas).toBeVisible();
    await expect(page.locator(".viewport .hint")).toHaveCount(0);
    return job.inputValue();
  }
  await page.goto("/");
  await click("新建项目");
  await page
    .getByLabel("项目名称")
    .fill("布局自检-" + randomUUID().slice(0, 8));
  await page.getByPlaceholder("例如 教四 115").fill("测试房间");
  await page.getByLabel("场景说明").fill("共用模型");
  await page.locator("input[type=file]").setInputFiles({
    name: "floor.stl",
    mimeType: "application/octet-stream",
    buffer: Buffer.from(
      "solid floor\nfacet normal 0 0 1\nouter loop\nvertex 0 0 0\nvertex 4 0 0\nvertex 0 5 0\nendloop\nendfacet\nendsolid floor\n",
    ),
  });
  await page.getByLabel("模型单位").selectOption("m");
  const created = page.waitForResponse(
    (r) => r.request().method() === "POST" && r.url().endsWith("/projects/initialize"),
  );
  await click("创建项目");
  const project = await (await created).json();
  const [scene]=(await get("projects/"+project.project_id+"/scenes")).items;
  await expect(canvas).toBeVisible();
  const original = await job.inputValue();
  await click("单点");
  await page.getByLabel("单点X").fill("1");
  await click("预览UE 终端点列");
  await click("保存 1 个 UE 终端点");
  await expect(page.getByText("已保存 1", { exact: true })).toBeVisible();
  await expect(rows.first()).toContainText("U001");
  await click("BS 基站点");
  await click("单点");
  await page.getByLabel("单点X").fill("2");
  await click("预览BS 基站点列");
  await click("保存 1 个 BS 基站点");
  await expect(page.getByText("已保存 1", { exact: true })).toBeVisible();

  const blank = await addJob("空白布局", false);
  await expect(rows).toHaveCount(0);
  await click("BS 基站点");
  await expect(rows).toHaveCount(0);
  await job.selectOption(original);
  await click("UE 终端点");
  await expect(rows.first()).toContainText("U001");
  const clone = await addJob("工位模拟 · 手机集中复核 · 17 站 × 6 组", true);
  const desktop = page.viewportSize();
  for (const [width, height] of [[320,640], [390,844], [430,800], [768,1024], [844,390]]) {
    await page.setViewportSize({ width, height });
    const bar = page.locator(".jobTools");
    const bounds = await bar.evaluate(el => [...el.children].map(child => child.getBoundingClientRect().y));
    expect(Math.max(...bounds) - Math.min(...bounds)).toBeLessThan(4);
    expect(await bar.evaluate(el => el.scrollWidth <= el.clientWidth)).toBeTruthy();
    await expect(page.locator(".visual .viewport :is(.floating,.xyz)")).toHaveCount(0);
    expect(await page.evaluate(() => document.documentElement.scrollWidth)).toBeLessThanOrEqual(width);
    if (width < 500) {
      expect((await canvas.boundingBox()).y).toBeLessThan(240);
      await page.screenshot({path: info.outputPath("phone-"+width+".png")});
    }
  }
  await page.setViewportSize(desktop);
  await expect(rows.first()).toContainText("U001");
  expect(new Set([original, blank, clone]).size).toBe(3);
  for (const [key, field] of [
    ["locations", "location_id"],
    ["tx-sites", "tx_site_id"],
  ]) {
    const [a, b, c] = await Promise.all(
      [original, blank, clone].map((id) => get("jobs/" + id + "/" + key)),
    );
    expect(a.items).toHaveLength(1);
    expect(b.items).toHaveLength(0);
    expect(c.items).toHaveLength(1);
    expect(c.items[0][field]).not.toBe(a.items[0][field]);
    expect(c.items[0].code).toBe(a.items[0].code);
    expect(c.items[0].xyz_m).toEqual(a.items[0].xyz_m);
  }
  await rows.first().locator("button").click();
  await click("修改");
  await page.getByLabel("点名", { exact: true }).fill("C001");
  await page.getByLabel("修改点X").fill("3");
  await click("保存修改");
  await expect(rows.first()).toContainText("C001");
  await click("BS 基站点");
  await rows.first().locator("button").click();
  await page.getByTitle("删除已保存点").click();
  await click("确认删除");
  await expect(rows).toHaveCount(0);
  await page.reload();
  await expect(job).toHaveValue(clone);
  await expect(rows.first()).toContainText("C001");
  await expect(rows.first()).toContainText("3.00 /");
  await expect(canvas).toBeVisible();
  await page.screenshot({ path: info.outputPath("clone.png") });
  await job.selectOption(original);
  await expect(rows.first()).toContainText("U001");
  await expect(rows.first()).toContainText("1.00 /");
  await click("BS 基站点");
  await expect(rows.first()).toContainText("B001");
  await expect(rows.first()).toContainText("2.00 /");
  const scenes = await get("projects/" + scene.project_id + "/scenes");
  expect(scenes.items.map((s) => s.scene_version_id)).toEqual([
    scene.scene_version_id,
  ]);
  const jobs = await get("scenes/" + scene.scene_version_id + "/jobs");
  expect(jobs.items.map((j) => j.job_id).sort()).toEqual(
    [original, blank, clone].sort(),
  );
  expect(uploads).toHaveLength(1);
  expect(models.length).toBeGreaterThanOrEqual(3);
  expect([...new Set(models)]).toEqual([
    "/api/v1/assets/" + scene.model_asset_id + "/content",
  ]);
  expect(errors).toEqual([]);
});
