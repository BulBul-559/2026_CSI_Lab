import { ref, watch } from "vue";

export const themes = {
  system: "跟随系统",
  light: "浅色",
  dark: "深色",
  auto: "定时切换（19–7 时深色）",
};
type Theme = keyof typeof themes;
const key = "csi.appearance";
const media = window.matchMedia("(prefers-color-scheme: dark)");
function preference(): Theme {
  try {
    const value = localStorage.getItem(key);
    if (value && Object.hasOwn(themes, value)) return value as Theme;
  } catch {}
  return "system";
}
export const mode = ref<Theme>(preference());
export const dark = ref(false);
let timer: number | undefined;
function sync() {
  clearTimeout(timer);
  const time = new Date();
  if (mode.value === "auto") {
    const next = new Date(time);
    const h = time.getHours();
    next.setHours(h < 7 ? 7 : h < 19 ? 19 : 31, 0, 0, 0);
    timer = window.setTimeout(sync, next.getTime() - time.getTime());
  }
  dark.value =
    mode.value === "system"
      ? media.matches
      : mode.value === "auto"
        ? time.getHours() < 7 || time.getHours() >= 19
        : mode.value === "dark";
  const root = document.documentElement;
  root.dataset.theme = dark.value ? "dark" : "light";
  const themeColor = document.querySelector<HTMLMetaElement>(
    'meta[name="theme-color"]',
  );
  if (themeColor)
    themeColor.content = getComputedStyle(root).getPropertyValue("--nav").trim();
}
watch(
  mode,
  () => {
    try {
      localStorage.setItem(key, mode.value);
    } catch {}
    sync();
  },
  { flush: "sync" },
);
media.addEventListener("change", sync);
window.addEventListener("storage", (e) => {
  if (e.key === key || !e.key) mode.value = preference();
});
document.addEventListener("visibilitychange", sync);
sync();
