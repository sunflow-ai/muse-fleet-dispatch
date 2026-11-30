// 界面状态（Zustand）。持久化沿用 ui3 的 localStorage 键：hark-theme（与 /studio、/workbench 共用）、dispatch-md、
// dispatch-drafts（每台机器 / 每个会话一份草稿）、dispatch-aliases（旧版本地别名，只读兜底并一次性迁到服务端）。
import { create } from "zustand";
import type { ConnMode, FileMeta } from "@/lib/types";

export type Theme = "system" | "light" | "dark";
export interface Pending { key: string; text: string; at: number; state: "sending" | "failed"; err?: string; target: string; kind: "msg" | "new"; after?: number }
export interface PreviewState { files: FileMeta[]; index: number }

function read<T>(k: string, d: T): T {
  try {
    const v = localStorage.getItem(k);
    return v == null ? d : (JSON.parse(v) as T);
  } catch {
    return d;
  }
}
function write(k: string, v: unknown) {
  try { localStorage.setItem(k, typeof v === "string" ? v : JSON.stringify(v)); } catch { /* 配额 / 隐私模式 */ }
}
// 中栏下限 480px：左右栏宽度之和不得把对话主栏挤到 480px 以下。
const MID_MIN = 480;
const vw = () => { try { return window.innerWidth || 1280; } catch { return 1280; } };
const readTheme = (): Theme => {
  let m: string | null = null;
  try { m = localStorage.getItem("hark-theme") ?? localStorage.getItem("wb-theme"); } catch { m = null; }
  return m === "light" || m === "dark" ? m : "system";
};

export type LayoutPreset = "default" | "wideNav" | "wideSessions" | "focus";

export interface UI {
  theme: Theme; md: boolean; drafts: Record<string, string>; seen: Record<string, number>; previewW: number; navW: number; sessionsW: number; navCollapsed: boolean; sessionsCollapsed: boolean; focus: boolean; notify: boolean;
  localAliases: Record<string, string>; pending: Record<string, Pending[]>; preview: PreviewState | null;
  conn: { mode: ConnMode; detail?: string }; manualCopy: { text: string; label: string } | null; paletteOpen: boolean; helpOpen: boolean;
  setTheme: (t: Theme) => void; cycleTheme: () => Theme; toggleMd: () => void; setDraft: (k: string, v: string) => void;
  markSeen: (thread: string, cursor: number) => void; markAllSeen: (rows: { thread_id: string; cursor: number }[]) => void; setPreviewW: (w: number) => void; setNavW: (w: number) => void; setSessionsW: (w: number) => void; toggleNav: () => void; toggleSessions: () => void; toggleFocus: () => void; applyPreset: (p: LayoutPreset) => void; setNotify: (v: boolean) => void;
  addPending: (thread: string, p: Pending) => void; updPending: (thread: string, key: string, patch: Partial<Pending> | null) => void;
  openPreview: (files: FileMeta[], index: number) => void; closePreview: () => void; stepPreview: (d: number) => void;
  setConn: (mode: ConnMode, detail?: string) => void; setManualCopy: (v: { text: string; label: string } | null) => void;
  setPalette: (v: boolean) => void; setHelp: (v: boolean) => void;
}

export const applyTheme = (t: Theme) => {
  const dark = t === "dark" || (t !== "light" && matchMedia("(prefers-color-scheme: dark)").matches);
  document.documentElement.dataset.theme = dark ? "dark" : "light";
  document.documentElement.style.colorScheme = dark ? "dark" : "light";
};

export const useUI = create<UI>((set, get) => ({
  theme: readTheme(),
  md: (() => { try { return localStorage.getItem("dispatch-md") !== "0"; } catch { return true; } })(),
  drafts: read<Record<string, string>>("dispatch-drafts", {}),
  seen: read<Record<string, number>>("dispatch-seen", {}),
  previewW: read<number>("dispatch-preview-w", 520),
  navW: read<number>("dispatch-nav-w", 240),
  sessionsW: read<number>("dispatch-sessions-w", 300),
  navCollapsed: read<boolean>("dispatch-nav-collapsed", false),
  sessionsCollapsed: read<boolean>("dispatch-sessions-collapsed", true),
  focus: false,
  notify: read<boolean>("dispatch-notify", false),
  localAliases: read<Record<string, string>>("dispatch-aliases", {}),
  pending: {}, preview: null, conn: { mode: "connecting" }, manualCopy: null, paletteOpen: false, helpOpen: false,
  setTheme: (t) => { write("hark-theme", t); applyTheme(t); set({ theme: t }); },
  cycleTheme: () => {
    const o: Theme[] = ["system", "light", "dark"];
    const n = o[(o.indexOf(get().theme) + 1) % 3] as Theme;
    get().setTheme(n);
    return n;
  },
  toggleMd: () => { const md = !get().md; write("dispatch-md", md ? "1" : "0"); set({ md }); },
  setDraft: (k, v) => {
    const drafts = { ...get().drafts };
    if (v.trim()) drafts[k] = v; else delete drafts[k];
    write("dispatch-drafts", drafts);
    set({ drafts });
  },
  markSeen: (thread, cursor) => {
    if ((get().seen[thread] ?? 0) >= cursor) return;
    const seen = { ...get().seen, [thread]: cursor };
    const keys = Object.keys(seen);
    if (keys.length > 2000) for (const k of keys.slice(0, keys.length - 1500)) delete seen[k];
    write("dispatch-seen", seen);
    set({ seen });
  },
  // 一键已读：一次合并写回，避免逐条写 localStorage；只推进，不回退。
  markAllSeen: (rows) => {
    const seen = { ...get().seen };
    let changed = false;
    for (const r of rows) {
      if ((seen[r.thread_id] ?? 0) < r.cursor) { seen[r.thread_id] = r.cursor; changed = true; }
    }
    if (!changed) return;
    const keys = Object.keys(seen);
    if (keys.length > 2000) for (const k of keys.slice(0, keys.length - 1500)) delete seen[k];
    write("dispatch-seen", seen);
    set({ seen });
  },
  setPreviewW: (w) => { const v = Math.round(Math.min(1100, Math.max(360, w))); write("dispatch-preview-w", v); set({ previewW: v }); },
  setNavW: (w) => { const s = get(); const other = s.sessionsCollapsed ? 48 : s.sessionsW; const cap = Math.max(240, vw() - other - MID_MIN); const v = Math.round(Math.min(420, Math.max(240, Math.min(w, cap)))); write("dispatch-nav-w", v); set({ navW: v }); },
  setSessionsW: (w) => { const s = get(); const other = s.navCollapsed ? 64 : s.navW; const cap = Math.max(240, vw() - other - MID_MIN); const v = Math.round(Math.min(520, Math.max(240, Math.min(w, cap)))); write("dispatch-sessions-w", v); set({ sessionsW: v }); },
  toggleNav: () => { const v = !get().navCollapsed; write("dispatch-nav-collapsed", v); set({ navCollapsed: v }); },
  toggleSessions: () => { const v = !get().sessionsCollapsed; write("dispatch-sessions-collapsed", v); set({ sessionsCollapsed: v }); },
  toggleFocus: () => set({ focus: !get().focus }),
  applyPreset: (p) => {
    const g = get();
    if (p === "focus") { if (!g.focus) g.toggleFocus(); return; }
    if (g.focus) g.toggleFocus();
    if (g.navCollapsed) g.toggleNav();
    if (g.sessionsCollapsed) g.toggleSessions();
    if (p === "default") { g.setNavW(240); g.setSessionsW(300); }
    else if (p === "wideNav") { g.setNavW(420); g.setSessionsW(300); }
    else if (p === "wideSessions") { g.setNavW(240); g.setSessionsW(520); }
  },
  setNotify: (v) => { write("dispatch-notify", v); set({ notify: v }); },
  addPending: (thread, p) => set({ pending: { ...get().pending, [thread]: [...(get().pending[thread] ?? []), p] } }),
  updPending: (thread, key, patch) => {
    const cur = get().pending[thread] ?? [];
    const next = patch === null ? cur.filter((p) => p.key !== key) : cur.map((p) => (p.key === key ? { ...p, ...patch } : p));
    set({ pending: { ...get().pending, [thread]: next } });
  },
  openPreview: (files, index) => set({ preview: { files, index: Math.max(0, Math.min(index, files.length - 1)) } }),
  closePreview: () => set({ preview: null }),
  stepPreview: (d) => {
    const p = get().preview;
    if (!p) return;
    set({ preview: { ...p, index: (p.index + d + p.files.length) % p.files.length } });
  },
  setConn: (mode, detail) => set({ conn: { mode, detail } }),
  setManualCopy: (v) => set({ manualCopy: v }),
  setPalette: (v) => set({ paletteOpen: v }),
  setHelp: (v) => set({ helpOpen: v }),
}));
