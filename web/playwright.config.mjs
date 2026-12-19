import { defineConfig } from "@playwright/test";
export default defineConfig({
  testDir: "tests",
  timeout: 45000,
  use: {
    baseURL: process.env.LAB_TEST_URL,
    channel: process.env.LAB_BROWSER || "chrome",
    launchOptions: { args: ["--enable-unsafe-swiftshader"] },
    screenshot: "only-on-failure",
    viewport: { width: 1440, height: 900 },
  },
  workers: 1,
});
