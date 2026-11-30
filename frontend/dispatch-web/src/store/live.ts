// 透传机器的 live 未读状态：latest 是内存态（轮询得来），seen 持久化在 localStorage。
import { create } from "zustand";
import type { LiveMessage } from "@/lib/livePipe";
import { latestRealAssistantId, type LiveMachineState } from "@/lib/liveUnread";

const KEY = "dispatch-live-seen";
const readSeen = (): Record<string, string> => {
  try { const v = JSON.parse(localStorage.getItem(KEY) ?? "{}"); return v && typeof v === "object" ? v as Record<string, string> : {}; } catch { return {}; }
};
const writeSeen = (v: Record<string, string>) => { try { localStorage.setItem(KEY, JSON.stringify(v)); } catch { /* 隐私模式 */ } };

export interface LiveStore {
  state: Record<string, LiveMachineState>;
  version: Record<string, string>;
  seen: Record<string, string>;
  /** 一次 history 结果：changed=false 时 msgs 为空，只更新 generating */
  apply: (mid: string, r: { msgs: readonly LiveMessage[]; changed: boolean; generating?: boolean; version?: string }) => void;
  markSeen: (mid: string) => void;
  markAllSeen: (mids: Iterable<string>) => void;
}

export const useLive = create<LiveStore>((set, get) => ({
  state: {},
  version: {},
  seen: readSeen(),
  apply: (mid, r) => {
    const prev = get().state[mid];
    const generating = r.generating ?? prev?.generating ?? false;
    let latest = prev?.latest;
    // 规则 4：0 条（页面重启 / 加载中）保留上一次的最新 id
    if (r.changed && r.msgs.length > 0) latest = latestRealAssistantId(r.msgs) ?? latest;
    const st: LiveMachineState = { latest, generating };
    const version = r.version ? { ...get().version, [mid]: r.version } : get().version;
    let seen = get().seen;
    // 首次见到这台机器：以当前最新为已读基线（否则一上来全是未读）
    if (latest && seen[mid] === undefined && !generating) { seen = { ...seen, [mid]: latest }; writeSeen(seen); }
    if (prev && prev.latest === st.latest && prev.generating === st.generating && version === get().version && seen === get().seen) return;
    set({ state: { ...get().state, [mid]: st }, version, seen });
  },
  markSeen: (mid) => {
    const st = get().state[mid];
    // 规则 3：只存真实 id；生成中不记（等生成完、新 id 落定再记）
    if (!st?.latest || st.generating || get().seen[mid] === st.latest) return;
    const seen = { ...get().seen, [mid]: st.latest };
    writeSeen(seen);
    set({ seen });
  },
  markAllSeen: (mids) => {
    const seen = { ...get().seen };
    let changed = false;
    for (const mid of mids) {
      const st = get().state[mid];
      if (st?.latest && !st.generating && seen[mid] !== st.latest) { seen[mid] = st.latest; changed = true; }
    }
    if (!changed) return;
    writeSeen(seen);
    set({ seen });
  },
}));
