// Reactive app-wide state.

import { reactive } from 'vue'

function readBoolStorage(key, fallback) {
  try {
    const raw = localStorage.getItem(key);
    if (raw === "1" || raw === "true") return true;
    if (raw === "0" || raw === "false") return false;
  } catch (_) {}
  return fallback;
}

function readIntStorage(key, fallback) {
  try {
    const raw = Number(localStorage.getItem(key));
    if (Number.isFinite(raw) && raw > 0) return Math.round(raw);
  } catch (_) {}
  return fallback;
}

export const ASSISTANT_DOCKED_KEY = "argusai.assistant.docked.v1";
export const ASSISTANT_DOCK_WIDTH_KEY = "argusai.assistant.dockWidth.v1";
export const PAIRED_CHAT_WIDTH_KEY = "argusai.assistant.pairedWidth.v1";

const defaultDocked = typeof window !== "undefined" ? window.innerWidth >= 1120 : false;

export const state = reactive({
  tasks: [],            // task metas
  loadingTasks: false,
  checks: [],           // available checks
  version: "",
  platform: "",         // "win32" | "darwin" | etc
  framelessWindow: false,
  customTitlebar: false,       // custom header drawn (Windows frameless OR macOS unified)
  nativeWindowControls: false, // macOS: native traffic lights own min/max/close
  titlebarInsetLeft: 0,        // macOS: left space reserved for the traffic lights
  assistantDocked: readBoolStorage(ASSISTANT_DOCKED_KEY, defaultDocked),
  assistantDockWidth: readIntStorage(ASSISTANT_DOCK_WIDTH_KEY, 440),
  pairedChatWidth: readIntStorage(PAIRED_CHAT_WIDTH_KEY, 0),
  outboundProxy: {
    active: false,
    mode: "direct",
    proxy_redacted: "",
    proxy_dns: true,
    apply_to_shell: true,
    strict_sandbox_net: false,
  },
});

export function setOutboundProxyStatus(status) {
  if (!status || typeof status !== "object") return;
  state.outboundProxy = {
    active: !!status.active,
    mode: String(status.mode || "direct"),
    proxy_redacted: String(status.proxy_redacted || ""),
    proxy_dns: status.proxy_dns !== false,
    apply_to_shell: status.apply_to_shell !== false,
    strict_sandbox_net: !!status.strict_sandbox_net,
  };
}

export function isMacPlatform() {
  if (state.platform) return state.platform === "darwin";
  if (typeof navigator !== "undefined") {
    return /mac|iphone|ipad|ipod/i.test(String(navigator.platform || navigator.userAgent || ""));
  }
  return false;
}

export function formatShortcut(combo) {
  const mac = isMacPlatform();
  return String(combo || "")
    .replace(/\bMod\+/g, mac ? "⌘" : "Ctrl+")
    .replace(/\bShift\+/g, mac ? "⇧" : "Shift+")
    .replace(/\bAlt\+/g, mac ? "⌥" : "Alt+");
}

// Toast helper — a simple timed message box.
export const toast = reactive({
  message: "",
  kind: "ok",           // ok | warn | error
  visible: false,
});

let toastTimer = null;
export function showToast(message, kind = "ok") {
  const normalizedKind = kind === "success" ? "ok" : (kind === "warning" ? "warn" : (kind || "ok"));
  toast.message = message;
  toast.kind = normalizedKind;
  toast.visible = true;
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => {
    toast.visible = false;
  }, 2500);
}
