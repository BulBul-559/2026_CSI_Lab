import { expect, test } from "@playwright/test";

const palettes = {
  light: {
    nav: "rgb(1, 58, 137)",
    action: "rgb(1, 58, 137)",
    foreground: "rgb(255, 255, 255)",
    hover: "rgb(48, 93, 159)",
    success: "rgb(8, 117, 82)",
  },
  dark: {
    nav: "rgb(12, 46, 95)",
    action: "rgb(137, 189, 255)",
    foreground: "rgb(8, 29, 61)",
    hover: "rgb(173, 210, 255)",
    success: "rgb(88, 214, 171)",
  },
};

test("北邮蓝主操作与设备在线状态独立，手机切换主题后保留偏好", async ({
  page,
}) => {
  test.skip(!!process.env.LAB_TEST_CODE, "使用免登录隔离库");
  await page.goto("/");
  const switcher = page.getByLabel("外观主题");
  const button = (name) => page.getByRole("button", { name, exact: true });
  const create = button("新建项目");
  for (const [mode, palette] of Object.entries(palettes)) {
    await page.setViewportSize({ width: mode === "dark" ? 390 : 1280, height: 840 });
    await switcher.selectOption(mode);
    await page.mouse.move(0, 0);
    await expect(page.locator("header.bar")).toHaveCSS("background-color", palette.nav);
    await expect(create).toHaveCSS("background-color", palette.action);
    await expect(create).toHaveCSS("color", palette.foreground);
    await create.hover();
    await expect(create).toHaveCSS("background-color", palette.hover);
    await button("管理").click();
    await expect(page.locator(".nodes .pill.verified").first()).toHaveCSS(
      "color", palette.success,
    );
    await expect(page.locator(".people .pill.current")).toHaveCSS("color", palette.action);
    expect(await page.evaluate(() => document.documentElement.scrollWidth <= innerWidth)).toBe(true);
    await button("采集").click();
  }
  await page.reload();
  await expect(switcher).toHaveValue("dark");
  await expect(page.locator("header.bar")).toHaveCSS("background-color", palettes.dark.nav);
});

test("独立 H5 查看器跟随系统外观", async ({ page }) => {
  await page.goto(process.env.LAB_VIEW_URL);
  await page.getByLabel("外观主题").selectOption("system");
  for (const [colorScheme, palette] of Object.entries(palettes)) {
    await page.emulateMedia({ colorScheme });
    await expect(page.locator("header.bar")).toHaveCSS("background-color", palette.nav);
    await expect(page.locator(".pick")).toHaveCSS("background-color", palette.action);
    await expect(page.locator(".pick")).toHaveCSS("color", palette.foreground);
  }
});
