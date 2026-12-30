import { expect, test } from "@playwright/test";

test("有线断开后不把旧广播标为在线", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/v1/inventory", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const board = json.devices.find((b) => b.firmware_id === 1);
    board.state = "unverified";
    board.links = [
      {
        ...board.links[0],
        path: "cache",
        port: "cache-1",
        info: null,
        state: "unverified",
        presence: {
          result: "heartbeat",
          at: json.at,
          seen_at: null,
          awaiting_wireless: true,
        },
      },
    ];
    await route.fulfill({ response, json });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "管理", exact: true }).click();
  const card = page
    .locator(".boards section")
    .filter({ hasText: "有线连接已断开" });
  await expect(card.locator(".pill")).toHaveText("待核验");
  await expect(card).toContainText("等待新的无线心跳或询问应答");
  await expect(card).not.toContainText("收到主动心跳");
});

test("同板各路径核验冲突时显示具体原因与各自回执", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/v1/inventory", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const board = json.devices.find((b) => b.firmware_id === 2);
    const usb = board.links.find((link) => link.info);
    board.state = "conflict";
    board.conflict_reason =
      "同一板卡各路径上报的空闲状态不一致，请等待设备稳定后重新检测";
    board.links = [
      { ...usb, path: "usb", port: "COM8", info: { ...usb.info, idle: true } },
      {
        ...usb,
        path: "ethernet",
        port: "169.254.195.90",
        info: { ...usb.info, idle: false },
      },
    ];
    await route.fulfill({ response, json });
  });
  await page.goto("/");
  await page.getByRole("button", { name: "管理", exact: true }).click();
  const card = page
    .locator(".boards section")
    .filter({ hasText: "空闲状态不一致" });
  await expect(card.locator(".pill")).toHaveText("设备冲突");
  await expect(
    card.locator(".detail").filter({ hasText: "COM8" }),
  ).toContainText("空闲");
  await expect(
    card.locator(".detail").filter({ hasText: "169.254.195.90" }),
  ).toContainText("忙碌");
  await expect(card).not.toContainText("解除重复");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
});

test("设备身份、接法差异、只读检查与独立试发", async ({ page }, info) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  const errors = [];
  page.on("pageerror", (e) => errors.push(e.message));
  const button = (name) => page.getByRole("button", { name, exact: true });
  await page.goto("/");
  await button("管理").click();
  await expect(page.locator(".diagram")).toBeVisible();
  await expect(page.locator(".identity").first()).toContainText("f00000000000");
  await button("改别名").first().click();
  await page.getByLabel("板卡别名").fill("窗边参考机");
  await button("保存").click();
  await expect(page.locator(".boards h3").first()).toHaveText("窗边参考机");
  await button("建预设").click();
  await page.getByLabel("预设名称").fill("网口与双 USB");
  await page.getByLabel("tx 预期板卡").selectOption("");
  await page.getByLabel("tx 预期接口").selectOption("ethernet");
  await page.getByLabel("B 预期接口").selectOption("usb");
  await button("保存预设").click();
  await expect(page.getByLabel("期望接法")).not.toHaveValue("");
  const setup = page.locator(".checker .configure");
  await setup.locator("summary").click();
  const second = setup.getByRole("checkbox").last();
  await second.uncheck();
  await page.locator(".checker").getByRole("button", { name: "编辑" }).click();
  await expect(page.getByLabel("tx 预期板卡")).toHaveValue("");
  await expect(page.getByLabel("B 预期接口")).toHaveValue("usb");
  const update = page.waitForRequest(
    (req) => req.method() === "PUT" && req.url().includes("/wiring/"),
  );
  await button("保存预设").click();
  const rules = (await update).postDataJSON().rules;
  expect(rules.find((r) => r.role === "tx")).toEqual({
    role: "tx",
    path: "ethernet",
  });
  expect(rules.find((r) => r.role === "B").path).toBe("usb");
  await expect(page.locator(".checker .edit")).toHaveCount(0);
  await second.check();
  await setup.locator("summary").click();
  await button("只读检查").click();
  await expect(page.locator(".checker .report")).toContainText("未试发");
  await expect(button("试发自检")).toBeDisabled();
  await page.getByLabel("按当前接法继续").check();
  await button("试发自检").click();
  await expect(button("确认试发")).toBeVisible();
  await page.screenshot({ path: info.outputPath("check.png") });
  await button("确认试发").click();
  await expect(page.locator(".checker .report")).toContainText("试发通过", {
    timeout: 14000,
  });
  await expect(page.locator(".report")).toContainText("已配对 20 个事件");
  await page.getByLabel("外观主题").selectOption("dark");
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(page.locator(".diagram")).not.toBeVisible();
  await expect(page.locator(".routes")).toContainText("Tx 桥接");
  expect(
    await page.evaluate(
      () => document.documentElement.scrollWidth <= innerWidth,
    ),
  ).toBe(true);
  await page.screenshot({
    path: info.outputPath("mobile.png"),
    fullPage: true,
  });
  await button("改别名").first().click();
  await page.getByLabel("板卡别名").fill("");
  await button("保存").click();
  await expect(page.locator(".boards h3").first()).toHaveText("C5 A");
  expect(errors).toEqual([]);
});

test("本机管理页展示换址信息、二维码并提交网卡名称", async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route("**/api/v1/inventory", async (route) => {
    const response = await route.fetch();
    const json = await response.json();
    const active = { name: "WLAN", address: "192.168.8.1" };
    json.network = {
      adapter: "",
      adapters: [active],
      active,
      discovery: true,
      node_port: 8781,
      url: "https://192.168.8.1:8792/",
      qr: "data:image/gif;base64,R0lGODlhAQABAAD/ACwAAAAAAQABAAACADs=",
    };
    json.binding = json.trial = null;
    await route.fulfill({ response, json });
  });
  await page.route("**/api/v1/network", (route) => route.fulfill({ json: {} }));
  await page.goto("/");
  await page.getByRole("button", { name: "管理", exact: true }).click();
  const lan = page.locator(".lan");
  await lan.locator("summary").click();
  await expect(lan.getByAltText("手机访问二维码")).toBeVisible();
  await expect(lan.getByRole("link")).toHaveAttribute(
    "href",
    "https://192.168.8.1:8792/",
  );
  expect(
    await lan.evaluate((el) => el.scrollWidth <= el.clientWidth),
  ).toBeTruthy();
  await lan.getByLabel("Hub 网卡").selectOption("WLAN");
  const sent = page.waitForRequest("**/api/v1/network");
  await lan.getByRole("button", { name: "应用" }).click();
  expect((await sent).postDataJSON()).toEqual({ adapter: "WLAN" });
});
