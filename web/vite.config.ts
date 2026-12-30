import { execFileSync } from "node:child_process";
import { existsSync } from "node:fs";
import { resolve } from "node:path";
import { defineConfig } from "vite";
import vue from "@vitejs/plugin-vue";
import { version } from "./package.json";

function revision() {
  const root = resolve(__dirname, "..");
  let hash = process.env.CSI_LAB_SOURCE_COMMIT;
  if (!hash && existsSync(resolve(root, ".git"))) {
    try {
      hash = execFileSync("git", ["rev-parse", "HEAD"], {
        cwd: root,
        encoding: "utf8",
        stdio: ["ignore", "pipe", "ignore"],
      }).trim();
    } catch {
      return null;
    }
  }
  return hash && /^[0-9a-f]{40}$/.test(hash) ? hash.slice(0, 12) : null;
}

export default defineConfig({
  plugins: [vue()],
  define: {
    __CSI_BUILD__: JSON.stringify({
      version,
      commit: revision(),
      builtAt: new Date().toISOString(),
    }),
  },
});
