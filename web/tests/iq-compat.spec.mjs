import { expect, test } from "@playwright/test";
import { randomUUID } from "node:crypto";

test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");

test("个人面板分别标明网页构建、Hub 和数据库版本", async ({ page }) => {
  const health = await (await page.request.get("/api/v1/health")).json();
  await page.goto("/");
  await page.locator("button.person").click();
  const panel = page.getByRole("region", { name: "系统版本" });
  await expect(panel).toContainText(`工作台 v${health.version}`);
  await expect(panel).toContainText(
    `Hub v${health.version} · 数据库结构 ${health.schema}`,
  );
  await expect(panel).toContainText(
    /网页构建于 .* · Git ([0-9a-f]{12}|未记录)/,
  );
});

test("旧版 Hub 仅显示 CSI，创建项目和 Job 沿用旧请求格式", async ({ page }) => {
  const iqCalls = [];
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.route("**/api/v1/health", (r) =>
    r.fulfill({ json: { version: "0.11.0", schema: 17, open_access: true } }),
  );
  page.on("request", (request) => {
    const { pathname } = new URL(request.url());
    if (
      /^\/api\/v1\/(iq\/|mode-operations|devices\/[^/]+\/(capabilities|probe-bridge))/.test(
        pathname,
      )
    )
      iqCalls.push(pathname);
  });
  await page.goto("/#observe/iq");
  await expect(page.getByRole("heading", { name: "实时观测" })).toBeVisible();
  await expect(page.getByRole("link", { name: "IQ 回放" })).toHaveCount(0);
  await button("管理").click();
  await expect(page.locator(".boards section").first()).toBeVisible();
  await expect(page.getByText("板载应用 · CSI / IQ")).toHaveCount(0);
  await button("数据").click();
  await expect(button("回收站")).toBeVisible();
  await expect(button("IQ")).toHaveCount(0);
  await button("关闭管理").click();
  await button("采集").click();
  await button("新建项目").click();
  await expect(page.getByLabel("首个 Job 采集类型")).toHaveCount(0);
  await page.getByLabel("项目名称").fill("CSI-" + randomUUID().slice(0, 8));
  await page.getByPlaceholder("例如 教四 115").fill("测试");
  await page.getByLabel("场景说明").fill("旧 Hub");
  await page.getByLabel("空场景").check();
  const project = page.waitForRequest("**/api/v1/projects/initialize");
  await button("创建项目").click();
  const scene = (await project).postDataJSON().scene;
  expect(scene).not.toHaveProperty("first_job_kind");
  expect(scene).not.toHaveProperty("first_job_source");
  await button("新建 Job").click();
  await expect(page.getByLabel("采集类型")).toHaveCount(0);
  const layout = page.waitForRequest("**/api/v1/scenes/*/layouts");
  await button("创建并布点").click();
  const body = (await layout).postDataJSON();
  expect(body).not.toHaveProperty("kind");
  expect(body).not.toHaveProperty("source");
  await expect(page.getByLabel("当前 Job").locator("option")).toHaveCount(2);
  expect(iqCalls).toEqual([]);
});

for (const badHealth of [{ status: 503 }, { json: { schema: "21" } }]) {
  test(
    "健康检查缺失或格式错误时 CSI 仍可用 " + JSON.stringify(badHealth),
    async ({ page }) => {
      await page.route("**/api/v1/health", (r) => r.fulfill(badHealth));
      await page.goto("/#observe/iq");
      await expect(
        page.getByRole("heading", { name: "实时观测" }),
      ).toBeVisible();
      await expect(page.getByRole("link", { name: "IQ 回放" })).toHaveCount(0);
      await expect(page.locator(".toast")).toHaveCount(0);
    },
  );
}
