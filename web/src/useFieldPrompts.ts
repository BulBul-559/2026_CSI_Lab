import { ref, watch, onUnmounted, onMounted } from "vue";
import type { Run } from "./useFieldConsole";

export const promptTypes = {
  settled: "静置结束",
  start: "录制开始",
  stop: "录制完成",
  transfer: "回传完成",
  fault: "设备异常",
  done: "本站全部配置通过",
};
type EventKey = keyof typeof promptTypes;
const prefs = "csi.field.";
function setting(name: string, fallback = false) {
  let initial = fallback;
  try {
    const v = localStorage.getItem(prefs + name);
    if (v !== null) initial = v === "true";
  } catch {}
  const flag = ref(initial);
  watch(flag, (v) => {
    try {
      localStorage.setItem(prefs + name, String(v));
    } catch {}
  });
  return flag;
}
export function mapGuide() {
  return setting("mapGuide", true);
}
export function fieldMode() {
  return setting("simple", false);
}
export function useFieldPrompts() {
  const tone = setting("tone"),
    vibration = setting("vibration"),
    awake = setting("awake");
  const flags = Object.fromEntries(
    (Object.keys(promptTypes) as EventKey[]).map((k) => [k, setting(k, true)]),
  ) as Record<EventKey, ReturnType<typeof setting>>;
  const audioNote = ref(""),
    vibrationNote = ref(""),
    powerNote = ref(""),
    lastMessage = ref("");
  const canVibrate = typeof navigator.vibrate === "function",
    canWake = window.isSecureContext && !!navigator.wakeLock;
  let context: AudioContext | undefined,
    lock: WakeLockSentinel | undefined,
    serial = 0,
    alive = true,
    requested = false;
  function stopVibration() {
    if (!canVibrate) return;
    try {
      navigator.vibrate(0);
    } catch {
      vibrationNote.value = "振动不可用";
    }
  }
  async function closeAudio() {
    const old = context;
    context = undefined;
    try {
      await old?.close();
    } catch {
      // A revoked or already closed context needs no further cleanup.
    }
  }
  async function enableAudio() {
    if (!tone.value) {
      void closeAudio();
      audioNote.value = "";
      return;
    }
    let current: AudioContext | undefined;
    try {
      current = context ??= new AudioContext();
      await current.resume();
      if (!alive || context !== current || !tone.value) return;
      audioNote.value =
        current.state === "running" ? "声音已启用" : "声音受到浏览器限制";
    } catch {
      if (alive && context === current && tone.value)
        audioNote.value = "浏览器未允许声音，将使用文字提示";
    }
  }
  async function updatePower() {
    requested = awake.value;
    const number = ++serial;
    const old = lock;
    lock = undefined;
    if (old) {
      try {
        await old.release();
      } catch {
        // Some hosts revoke a screen lock during a visibility transition.
      }
    }
    if (number !== serial || !alive) return;
    powerNote.value = "";
    if (!awake.value || !canWake) return;
    if (document.hidden) {
      powerNote.value = "已在后台释放常亮";
      return;
    }
    try {
      const grant = await navigator.wakeLock.request("screen");
      if (!alive || number !== serial || document.hidden || !awake.value) {
        await grant.release();
        return;
      }
      if (grant.released) {
        powerNote.value = "系统已释放常亮，可重新申请";
        return;
      }
      lock = grant;
      powerNote.value = "常亮已开启";
      grant.addEventListener(
        "release",
        () => {
          if (lock !== grant) return;
          lock = undefined;
          powerNote.value = "系统已释放常亮，可重新申请";
        },
        { once: true },
      );
    } catch {
      if (number === serial)
        powerNote.value = "系统未允许常亮，请检查权限和省电设置";
    }
  }
  async function visibility() {
    if (requested) void updatePower();
    if (document.hidden) {
      if (vibration.value) stopVibration();
      const current = context;
      try {
        await current?.suspend();
      } catch {
        if (document.hidden && context === current) void closeAudio();
      }
    } else if (context && tone.value) {
      void enableAudio();
    }
  }
  function silence() {
    if (!vibration.value) stopVibration();
  }
  function activate() {
    if (tone.value && context?.state !== "running") void enableAudio();
  }
  onMounted(() => {
    if (tone.value) audioNote.value = "操作页面后启用声音";
    if (awake.value) powerNote.value = "请手动申请本次常亮";
    document.addEventListener("visibilitychange", visibility);
    window.addEventListener("pointerup", activate);
    window.addEventListener("keydown", activate);
  });
  onUnmounted(() => {
    alive = false;
    void updatePower();
    void closeAudio();
    if (vibration.value) stopVibration();
    document.removeEventListener("visibilitychange", visibility);
    window.removeEventListener("pointerup", activate);
    window.removeEventListener("keydown", activate);
  });
  const seen = new Set<string>();
  let sounded = -Infinity;
  function signal(key: EventKey, id: string, quiet = false) {
    const event = key + "-" + id;
    if (!alive || seen.has(event)) return;
    seen.add(event);
    if (quiet || document.hidden) return;
    lastMessage.value = promptTypes[key];
    if (!flags[key].value || performance.now() - sounded < 700) return;
    sounded = performance.now();
    if (vibration.value && canVibrate) {
      try {
        vibrationNote.value = navigator.vibrate(
          key === "fault" ? [80, 50, 80] : 80,
        )
          ? ""
          : "浏览器未允许振动";
      } catch {
        vibrationNote.value = "振动不可用";
      }
    }
    if (tone.value && context?.state === "running") {
      try {
        const osc = context.createOscillator(),
          gain = context.createGain(),
          now = context.currentTime;
        osc.frequency.value =
          key === "fault" ? 330 : key === "done" ? 940 : 660;
        gain.gain.setValueAtTime(0, now);
        gain.gain.linearRampToValueAtTime(0.06, now + 0.01);
        gain.gain.exponentialRampToValueAtTime(0.0001, now + 0.16);
        osc.connect(gain).connect(context.destination);
        osc.start(now);
        osc.stop(now + 0.17);
      } catch {
        audioNote.value = "声音不可用，将保留文字提示";
      }
    }
  }
  function sealed(id: string, quiet = false) {
    // RANGE counters cover only cached lanes. Wait for the Hub's successful
    // seal to announce transfer, including wired lanes and their end records.
    signal("stop", id, quiet);
    signal("transfer", id, quiet);
  }
  function stage(r: Run, quiet: boolean) {
    if (r.state === "failed" || r.state === "interrupted") {
      signal("fault", r.run_id, quiet);
      return;
    }
    if (r.intent) return;
    if (r.state === "completed" && r.package_id) {
      sealed(r.run_id, quiet);
      return;
    }
    const n = [
      "settling",
      "arming",
      "recording",
      "draining",
      "finalizing",
    ].indexOf(r.state);
    if (n >= 1 && r.settle_ms > 0) signal("settled", r.run_id, quiet || n > 2);
    if (n >= 2) signal("start", r.run_id, quiet || n > 2);
    if (n >= 3) signal("stop", r.run_id, quiet);
  }
  return {
    tone,
    vibration,
    awake,
    flags,
    audioNote,
    vibrationNote,
    powerNote,
    lastMessage,
    canWake,
    canVibrate,
    enableAudio,
    updatePower,
    silence,
    stage,
    sealed,
    signal,
  };
}
