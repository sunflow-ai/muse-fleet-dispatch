import type { Thread, ThreadTurn, DEvent } from "@/lib/types";
import { lazy, Suspense, useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState } from "react";
import { useNavigate, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { useVirtualizer } from "@tanstack/react-virtual";
import { ArrowDown, AlertTriangle, Archive, ArchiveRestore, Camera, ChevronLeft, Copy, Download, FileText, MessageSquare, MoreHorizontal, Pencil, Pin, PinOff, RotateCcw, RotateCw, SquarePen, Square, Trash2, Undo2 } from "lucide-react";
import { toast } from "@/lib/toast";
import { api, ApiError } from "@/lib/api";
import { mergeThreadWindow } from "@/lib/merge";
import { buildItems, filesOf, openDecisions, threadText, type Item } from "@/lib/thread";
import { mState, pickupText } from "@/lib/machine";
import { dur, clock, clockS } from "@/lib/time";
import { copyText } from "@/lib/copy";
import { qk, useNames, useThread, useThreads } from "@/data/queries";
import { cancelTurn, closeThread, deleteThread, exportThread, pinThread, renameThread, reopenThread, restoreThread, retryTurn, sendMessage } from "@/data/actions";
import { fetchLiveHistory, interruptLiveGeneration, sendLiveInput, resumeLiveInput, resolveUnknownTurn, clickLiveButton, mergeLiveMessages, expirePendingLive, applyPendingInterrupted, applyPendingUnknown, findTurnAssistantIndex, getFreshLiveMsgs, setLiveMsgsCache, touchLiveMsgsCache, pickScrollAnchor, anchorScrollDelta, liveVersionCache, liveSeqCache, POLL_FAIL_DEGRADED, POLL_FAIL_DOWN, POLL_STUCK_RUNNING_MS, pollBackoffMs, type LiveMessage, type PendingInterrupted, type PendingUnknown, type ScrollAnchor, type SendLiveCallbacks } from "@/lib/livePipe";
import { makeTraceId, sendErrorReason } from "@/lib/sendStates";
import { liveToItems, type LiveItemCache } from "@/lib/liveItems";
import { filesCaption } from "@/lib/attach";
import { useLive } from "@/store/live";
import { useUI } from "@/store/ui";
import { Avatar, Dot, Empty, Pill, STATUS } from "@/components/ui/misc";
import { Button, IconBtn } from "@/components/ui/button";
import { Menu } from "@/components/ui/menu";
import { Dialog } from "@/components/ui/dialog";
import { Input } from "@/components/ui/input";
import { ThreadSkeleton } from "@/app/ThreadSkeleton";
import { Composer, type ComposerHandle } from "./Composer";
import { BoxDeadlineBar } from "./BoxDeadlineBar";
import { decisionFrom, firstFlags, ItemList, ItemView, MeBubble, type Ctx } from "./Items";
import { DecisionCard, useNow } from "@/components/cards/Decision";
import { useEscViewportToggle } from "./esc";

const LiveViewport = lazy(() => import("./LiveViewport").then((m) => ({ default: m.LiveViewport })));

const nearBottom = (el: HTMLElement, px = 140) => el.scrollHeight - el.scrollTop - el.clientHeight < px;

export function ThreadView() {
  const { tid = "" } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const q = useThread(tid);
  const names = useNames();
  const rows = useThreads();
  const rowsAll = useThreads("archived,deleted");
  const md = useUI((s) => s.md);
  const toggleMd = useUI((s) => s.toggleMd);
  const pending = useUI((s) => s.pending[q.data?.thread_id ?? tid]);
  const markSeen = useUI((s) => s.markSeen);
  const updPending = useUI((s) => s.updPending);
  const body = useRef<HTMLDivElement>(null);
  const comp = useRef<ComposerHandle>(null);
  const [unseen, setUnseen] = useState(0);
  const [viewportOpen, setViewportOpen] = useState(false);
  useEscViewportToggle(() => setViewportOpen((v) => !v));
  const [renaming, setRenaming] = useState<string | null>(null);
  const th = q.data;
  const threadId = th?.thread_id ?? tid;
  // 旧 tsk_ 链接 / 轮次 id 直达：服务端返回会话本体后，把地址换成规范的 thr_ 会话地址
  useEffect(() => {
    if (th && th.thread_id !== tid) nav(`/t/${encodeURIComponent(th.thread_id)}`, { replace: true });
  }, [th, tid, nav]);
  const row = rows.data?.find((r) => r.thread_id === threadId) ?? rowsAll.data?.find((r) => r.thread_id === threadId);
  const turnList: ThreadTurn[] = th?.turns ?? (th as any)?.tasks ?? [];
  const main = turnList.filter((t: ThreadTurn) => !t.parent_id || (t.kind !== "child" && t.kind !== "relay"));
  const root = main[0];
  const latest = main[main.length - 1];
  const mid = root?.machine_id ?? row?.machine_id ?? "";
  const m = names.get(mid);
  const isLive = !!m?.passthrough;
  const st = mState(m, names.fetchedAt);

  // ── 透传机器：网页 live 消息是单一真相源（DB 轮次已冻住，且与网页历史重叠、无可靠 id 对应，所以替换而不拼接）──
  // 双渲染修复：挂载只用 30 秒内的新鲜快照；过期快照返回 undefined → liveMsgs 为空 → 骨架等首轮询（见 liveAwaitingFirst）。
  const [liveMsgs, setLiveMsgs] = useState<LiveMessage[]>(() => (mid && getFreshLiveMsgs(mid)) || []);
  const [isLiveRunning, setIsLiveRunning] = useState(false);
  // v2 轮询健康（§2.7.2）：连续失败计数 + 最后同步时间（头 pill 与「已断开」横幅用）
  const [pollFail, setPollFail] = useState(0);
  const [lastSyncAt, setLastSyncAt] = useState<number | null>(null);
  const [liveHasLoaded, setLiveHasLoaded] = useState(false);
  // v2 点击状态：正在点击的按钮文案（渲染「点击中…」）
  const [clicking, setClicking] = useState<string | null>(null);
  // v2 审批高亮：最近一次 approval_required 事件时间戳
  const [approvalAt, setApprovalAt] = useState(0);
  // 机器切换：先用新鲜的保温缓存（30 秒内），过期则清空等首轮询（不能把上一台机器的消息带过来，也不能刷过期快照）
  useEffect(() => {
    if (!isLive || !mid) return;
    setLiveMsgs(getFreshLiveMsgs(mid) || []);
    setLiveHasLoaded(false);
    setPollFail(0);
    pollFailRef.current = 0;
    failSinceRef.current = null;
    setLastSyncAt(null);
    setClicking(null);
    clickingRef.current = null;
    setApprovalAt(0);
    anchorRef.current = null; // 换机器：旧锚点对新列表无意义（行 key 不同，留着也命中不了）
  }, [mid, isLive]);

  const inFlightRef = useRef(false);
  const rerunRef = useRef(false);
  const pollSeqRef = useRef(0);
  const pollFailRef = useRef(0);
  const failSinceRef = useRef<number | null>(null);
  // v2 发送代际计数（替代 localSendRef 布尔值，修 §1.4.2 竞态）：每次发送 +1，回调只认当前代
  const sendGenRef = useRef(0);
  const activeGenRef = useRef<number | null>(null);
  // 恢复流程单飞：同一 cid 同时只跑一个 resolveUnknownTurn
  const resumeRef = useRef<Set<string>>(new Set());
  // 重连次数上限：同一 cid 最多重连 3 次，之后退回轮询
  const reattachRef = useRef<Map<string, number>>(new Map());
  // P0-1 挂起的 interrupted 标志（E2E 1117-090213）：interrupted 事件到达时目标气泡
  // 尚不存在（占位已丢、正式回复未到）时记入，待下一次合并时补标；30 秒超时、
  // 新一轮发送、同 cid 重试/丢弃时清除。单机最多一个在途轮次，故只存一项。
  const pendingInterruptedRef = useRef<PendingInterrupted | null>(null);
  // 挂起的 unknown 标志（注入门禁，E2E 1117-110337）：handleUnknown 标 unknown
  // 时记入，待下一次合并补标——轮询合并会用 history 里的正式消息
  // （无 send_state）替换掉已标 unknown 的用户消息，不挂起则标志闪一下
  // 就被洗掉；目标尚不在列表里时同样挂起。30 秒超时、
  // 新一轮发送、同 cid 重试/丢弃、结局定多时清除。
  const pendingUnknownRef = useRef<PendingUnknown | null>(null);
  // 补标挂起的 interrupted / unknown 标志（在 setLiveMsgs updater 内调用：与已有的
  // setLiveMsgsCache 同属幂等的 ref/cache 写，StrictMode 双跑无害）。
  const applyPending = useCallback((merged: LiveMessage[]): LiveMessage[] => {
    const p = pendingInterruptedRef.current;
    if (p) {
      const r = applyPendingInterrupted(merged, p);
      if (r.done) pendingInterruptedRef.current = null;
      merged = r.msgs;
    }
    const u = pendingUnknownRef.current;
    if (u) {
      const r = applyPendingUnknown(merged, u);
      if (r.done) pendingUnknownRef.current = null;
      merged = r.msgs;
    }
    return merged;
  }, []);
  const clickingRef = useRef<string | null>(null);
  const liveMsgsRef = useRef<LiveMessage[]>(liveMsgs);
  liveMsgsRef.current = liveMsgs;
  const liveRafRef = useRef<number | null>(null);
  useEffect(() => {
    return () => {
      if (liveRafRef.current !== null) {
        if (typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(liveRafRef.current);
        else clearTimeout(liveRafRef.current);
        liveRafRef.current = null;
      }
    };
  }, []);
  // 所有拉取（定时轮询 / 发送完成 / 点按钮 / 打断）统一走这一个入口：单飞 + 序号丢弃 + 版本条件请求
  const loadRef = useRef<(force?: boolean) => Promise<void>>(async () => {});

  useEffect(() => {
    if (!isLive || !mid) return;
    let active = true;
    const load = async (force = false): Promise<void> => {
      if (inFlightRef.current) {
        if (force) rerunRef.current = true;
        return;
      }
      inFlightRef.current = true;
      const seq = ++pollSeqRef.current;
      // 本地没有消息时不带版本号，避免「版本没变 → 永远拿不到数据」
      const cachedVer = !force && liveMsgsRef.current.length > 0 ? liveVersionCache.get(mid) : undefined;
      // v2：有 seq 游标（A2 daemon）时走 since_seq 增量，否则走 since_version 全量
      const cachedSeq = !force ? liveSeqCache.get(mid) : undefined;
      const useSeq = cachedSeq !== undefined;
      try {
        const res = useSeq
          ? await fetchLiveHistory(mid, { sinceSeq: cachedSeq })
          : await fetchLiveHistory(mid, cachedVer);
        if (!active || seq !== pollSeqRef.current) return;
        if (!res.ok) {
          // v2 失败判别（F4 修复）：失败不再等同于「无变化」——计数 + 退避 + 横幅，消息与未读状态不动
          pollFailRef.current += 1;
          if (failSinceRef.current === null) failSinceRef.current = Date.now();
          setPollFail(pollFailRef.current);
          if (Date.now() - failSinceRef.current > POLL_STUCK_RUNNING_MS) setIsLiveRunning(false);
          return;
        }
        // 成功：复位失败计数
        pollFailRef.current = 0;
        failSinceRef.current = null;
        setPollFail(0);
        setLastSyncAt(Date.now());
        setLiveHasLoaded(true);
        // 轮询成功即证明缓存内容仍新鲜（changed:false 也一样）：刷新写入时刻，
        // 否则打开的会话越久、缓存时间戳越旧，切走再回来会被误判过期。
        touchLiveMsgsCache(mid);
        if (res.version) liveVersionCache.set(mid, res.version);
        if (res.seq != null) liveSeqCache.set(mid, res.seq);
        // 同步给未读角标（不必等后台 10 秒轮询）
        useLive.getState().apply(mid, { msgs: res, changed: res.changed !== false, generating: res.generating, version: res.version });
        if (res.generating === true) setIsLiveRunning(true);
        else if (res.generating === false && activeGenRef.current === null) setIsLiveRunning(false);
        if (res.changed === false || res.length === 0) {
          // 规则：页面重启短暂返回 0 条时保留上一份，不倒退回 DB
          setLiveMsgs((prev) => expirePendingLive(prev));
          return;
        }
        // 滚动锚点：合并前（DOM 还是旧列表时）记下视口内最后一条可见行，
        // 合并渲染后由 liveMsgs 的 layout effect 把它放回原位。
        captureAnchor();
        setLiveMsgs((prev) => {
          // P1-1：把轮询的 generating 传给合并，生成中的空占位不被规则③丢掉；
          // P0-1：合并后补标挂起的 interrupted 标志（正式回复晚到时）。
          const merged = applyPending(mergeLiveMessages(prev, res, Date.now(), { delta: useSeq, generating: res.generating }));
          setLiveMsgsCache(mid, merged);
          return merged;
        });
      } finally {
        inFlightRef.current = false;
        if (rerunRef.current && active) {
          rerunRef.current = false;
          void load(true);
        }
      }
    };
    loadRef.current = load;
    void load();
    // 执行中或视口开启时 1000ms，平时 2000ms；失败时按 2s→4s→8s→15s 退避（成功复位）
    let timer: ReturnType<typeof setTimeout> | undefined;
    const tick = () => {
      void load().finally(() => {
        if (!active) return;
        const fails = pollFailRef.current;
        const delay = fails > 0 ? pollBackoffMs(fails) : (isLiveRunning || viewportOpen) ? 1000 : 2000;
        timer = setTimeout(tick, delay);
      });
    };
    timer = setTimeout(tick, (isLiveRunning || viewportOpen) ? 1000 : 2000);
    return () => {
      active = false;
      clearTimeout(timer);
      loadRef.current = async () => {};
    };
  }, [isLive, mid, isLiveRunning, viewportOpen]);

  const stick = useRef(true);
  // 滚动锚点（双渲染修复）：未贴底时，合并前记下视口内最后一条可见行
  // （captureAnchor，在 load()/回填的 setLiveMsgs 之前调用），合并渲染后
  // 由下面的 layout effect 把它放回原位——窗口滑动删掉顶部旧消息时，
  // 视口内容会整体上移，不锚定就等于把用户正在读的那行顶走；虚拟化阈值
  // 切换时同样保持锚点，消除「甩到顶再贴回」。贴底时不用锚（直接贴底）；
  // 锚点行滑出尾窗时放弃锚定（delta 为 null，不做滚动调整）。
  const anchorRef = useRef<ScrollAnchor | null>(null);
  const captureAnchor = useCallback(() => {
    const el = body.current;
    if (!el || stick.current) { anchorRef.current = null; return; }
    anchorRef.current = pickScrollAnchor(el);
  }, []);
  // 锚点恢复：每次 liveMsgs 变化后消费一次（只消费一次，避免旧锚点被后来的
  // 无关渲染误用）。与贴底 effect 声明顺序无关：贴底时这里直接返回。
  useLayoutEffect(() => {
    const a = anchorRef.current;
    if (!a) return;
    anchorRef.current = null;
    const el = body.current;
    if (!el || stick.current) return;
    const d = anchorScrollDelta(el, a);
    if (d !== null && d !== 0) el.scrollTop += d;
  }, [liveMsgs]);
  // 网页按钮：稳定引用（liveToItems 会缓存按钮条目），真正的 mid / 拉取走 ref
  const midRef = useRef(mid);
  midRef.current = mid;

  // ── v2 流处理（新发送与重试/重连共用）──
  // 构造一次流的回调集：delta 用 rAF 节流刷入；gen 隔离并发流（旧流的终结回调不碰新流的状态）。
  // onBreak 只用于重连：重连流再次断开时通知调用方（新发送的断流直接走 handleUnknown）。
  const makeStreamCallbacks = (
    clientMsgId: string,
    asstMsgId: string,
    traceId: string,
    hooks?: { onFirstEvent?: () => void; onBreak?: () => void },
  ): SendLiveCallbacks => {
    const gen = ++sendGenRef.current;
    activeGenRef.current = gen;
    const machine = midRef.current;
    let deltaBuf = "";
    const flushDelta = () => {
      if (!deltaBuf) {
        liveRafRef.current = null;
        return;
      }
      const chunk = deltaBuf;
      deltaBuf = "";
      liveRafRef.current = null;
      setLiveMsgs((prev) =>
        prev.map((m) => (m.id === asstMsgId ? { ...m, text: m.text + chunk } : m))
      );
    };
    const stopRaf = () => {
      if (liveRafRef.current !== null) {
        if (typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(liveRafRef.current);
        else clearTimeout(liveRafRef.current);
        liveRafRef.current = null;
      }
      deltaBuf = "";
    };
    const clearGen = () => {
      if (activeGenRef.current === gen) activeGenRef.current = null;
    };
    const dbg = (msg: string) => console.debug(`[${traceId}] [${machine}] ${msg}`);
    return {
      onStatus: () => {
        // queued/typing/starting/thinking 都不是回执：状态只由 sent 事件驱动
      },
      onSent: (rcpt) => {
        hooks?.onFirstEvent?.();
        dbg(`sent seq=${rcpt.seq ?? "?"} dom=${rcpt.dom_msg_id ?? "?"}`);
        setLiveMsgs((prev) => prev.map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "sent" as const, dom_msg_id: rcpt.dom_msg_id, seq: rcpt.seq ?? m.seq } : m)));
      },
      onDelta: (chunk) => {
        hooks?.onFirstEvent?.();
        deltaBuf += chunk;
        if (liveRafRef.current === null) {
          liveRafRef.current = typeof requestAnimationFrame !== "undefined"
            ? requestAnimationFrame(flushDelta)
            : (setTimeout(flushDelta, 16) as unknown as number);
        }
      },
      onResumed: (textSoFar) => {
        hooks?.onFirstEvent?.();
        // 重连恢复：替换（非追加）本地累积正文
        setLiveMsgs((prev) => prev.map((m) => (m.id === asstMsgId ? { ...m, text: textSoFar } : m)));
      },
      onApproval: (_buttons, question) => {
        setApprovalAt(Date.now());
        toast.message("对方需要你确认" + (question ? `：${question}` : ""));
        void loadRef.current(true);
      },
      onDone: (fullText, meta) => {
        hooks?.onFirstEvent?.();
        stopRaf();
        clearGen();
        dbg(`done truncated=${!!meta?.truncated}`);
        setLiveMsgs((prev) => prev.map((m) => {
          if (m.id === asstMsgId) return { ...m, text: fullText || m.text, ...(meta?.truncated ? { truncated: true } : {}) };
          if (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) && (!m.send_state || m.send_state === "sending" || m.send_state === "unknown")) return { ...m, send_state: "sent" as const };
          return m;
        }));
        setTimeout(() => void loadRef.current(true), 800);
      },
      onInterrupted: (partial) => {
        hooks?.onFirstEvent?.();
        stopRaf();
        clearGen();
        dbg("interrupted");
        setLiveMsgs((prev) => {
          // 先找占位；占位已被 mergeFull 丢掉时（正常情况：生成中途轮询已拿到
          // 正式回复），按轮次定位本轮用户消息之后、下一条用户消息之前的
          // 第一条 assistant 回复——与 carryTerminalFlags 第三级匹配同构
          // （findTurnAssistantIndex 是同一规则的唯一实现）。
          let ai = prev.findIndex((m) => m.id === asstMsgId);
          if (ai < 0) ai = findTurnAssistantIndex(prev, clientMsgId);
          // P0-1：目标尚不存在（占位已丢、正式回复未到）时不丢弃事件，
          // 挂起待下一次合并补标（同值重复写幂等，StrictMode 双跑无害）。
          if (ai < 0) {
            pendingInterruptedRef.current = { clientMsgId, partial, at: Date.now() };
          }
          return prev.map((m, j) => {
            if (j === ai) {
              if (m.id === asstMsgId) return { ...m, text: partial || m.text, interrupted: true };
              // 正式回复：正文只延长不缩短（stop 后 DOM 还在追赶，正式回复通常已比 partial 更长）
              const cur = m.text ?? "";
              return { ...m, interrupted: true, text: cur.length >= partial.length ? cur : partial };
            }
            // 没拿到回执就被打断：发送是否成功未知，交给轮询按 client_msg_id 确认
            if (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) && m.send_state === "sending") return { ...m, send_state: "unknown" as const };
            return m;
          });
        });
        setIsLiveRunning(false);
        setTimeout(() => void loadRef.current(true), 500);
      },
      onAlreadySent: (rcpt) => {
        hooks?.onFirstEvent?.();
        stopRaf();
        clearGen();
        dbg(`already-sent (409 dedup) seq=${rcpt.seq ?? "?"}`);
        setLiveMsgs((prev) => prev.map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "sent" as const, dom_msg_id: rcpt.dom_msg_id, seq: rcpt.seq ?? m.seq } : m)));
        void loadRef.current(true);
      },
      onError: (err, info) => {
        stopRaf();
        clearGen();
        if (info?.terminal) {
          dbg(`error terminal code=${info.code ?? "?"} ${err}`);
          setIsLiveRunning(false);
          setLiveMsgs((prev) => prev
            .filter((m) => !(m.id === asstMsgId && !(m.text || "").trim()))
            .map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "failed" as const, send_error: info.code } : m)));
          toast.error("发送失败：" + sendErrorReason(info.code));
          void loadRef.current(true);
        } else {
          // 非终结错误（建连超时 / 网络 / 流停滞）：outcome 未知，走恢复流程
          if (hooks?.onBreak) hooks.onBreak();
          else void handleUnknown(clientMsgId, asstMsgId, traceId, info?.code);
        }
      },
      onUnknown: (partial, info) => {
        stopRaf();
        clearGen();
        if (hooks?.onBreak) hooks.onBreak();
        else void handleUnknown(clientMsgId, asstMsgId, traceId, info?.code, partial);
      },
    };
  };

  // unknown 恢复流程（§2.3.3）：turn-state 3 次 → 历史轮询回填 → 仍未知则留 Retry。
  const handleUnknown = async (clientMsgId: string, asstMsgId: string, traceId: string, code?: string, partial?: string) => {
    const machine = midRef.current;
    if (!machine) return;
    if (resumeRef.current.has(clientMsgId)) return;
    resumeRef.current.add(clientMsgId);
    console.debug(`[${traceId}] [${machine}] unknown code=${code ?? "?"} — resolving via turn-state`);
    // 先标 unknown（绝不按完成呈现），保留已累积的正文。
    // 按 cid 定位本轮用户消息（注入门禁 E2E 1117-110337）：轮询确认发送后，
    // 乐观 live-u-<cid> 已被正式消息（DOM id）替换，只按 id 匹配永远找不到
    // 目标，标志从未落下。挂起标志同步记入 ref：随后的历史回填合并
    // 会用无 send_state 的正式消息替换掉已标 unknown 的用户消息，靠 ref 在合并后补标。
    pendingUnknownRef.current = { clientMsgId, at: Date.now() };
    setLiveMsgs((prev) => prev.map((m) => {
      if (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId)) return { ...m, send_state: "unknown" as const, unknown_exhausted: false };
      if (m.id === asstMsgId && partial !== undefined) return { ...m, text: partial || m.text };
      return m;
    }));
    try {
      const r = await resolveUnknownTurn(machine, clientMsgId);
      // 回填的历史是新鲜真相：先 merge（乐观气泡可能已被正式消息替换，后续的状态更新对消失的气泡是 no-op）
      if (r.history) {
        captureAnchor();
        setLiveMsgs((prev) => {
          const merged = applyPending(mergeLiveMessages(prev, r.history!));
          setLiveMsgsCache(machine, merged);
          return merged;
        });
      }
      // 结局定多：从这里起恢复流程的结论拥有该用户消息的状态，
      // 挂起标志作废（否则下一次轮询合并会把已定多的 sent/failed 重新标回 unknown）。
      pendingUnknownRef.current = null;
      if (r.outcome === "done") {
        reattachRef.current.delete(clientMsgId);
        setIsLiveRunning(false);
        setLiveMsgs((prev) => prev.map((m) => {
          if (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId)) return { ...m, send_state: "sent" as const, dom_msg_id: r.turn?.dom_msg_id ?? m.dom_msg_id, seq: r.turn?.seq ?? m.seq };
          if (m.id === asstMsgId) return { ...m, text: r.turn?.text || m.text, ...(r.turn?.truncated ? { truncated: true } : {}) };
          return m;
        }));
        void loadRef.current(true);
      } else if (r.outcome === "failed") {
        reattachRef.current.delete(clientMsgId);
        setIsLiveRunning(false);
        setLiveMsgs((prev) => prev.map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "failed" as const, send_error: r.turn?.error?.code } : m)));
        toast.error("发送失败：" + sendErrorReason(r.turn?.error?.code));
      } else if (r.outcome === "interrupted") {
        reattachRef.current.delete(clientMsgId);
        setIsLiveRunning(false);
        setLiveMsgs((prev) => prev.map((m) => {
          if (m.id === asstMsgId) return { ...m, text: r.turn?.text || m.text, interrupted: true };
          if (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId)) return { ...m, send_state: "sent" as const };
          return m;
        }));
        void loadRef.current(true);
      } else if (r.outcome === "active") {
        // 轮次还在跑：尝试重连流（每 cid 最多 3 次）；失败则标 sent 靠轮询等回复
        const tries = reattachRef.current.get(clientMsgId) ?? 0;
        if (tries < 3) {
          reattachRef.current.set(clientMsgId, tries + 1);
          const ok = await tryReattach(machine, clientMsgId, asstMsgId, traceId);
          if (ok) return;
        }
        setLiveMsgs((prev) => prev.map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "sent" as const } : m)));
        void loadRef.current(true);
      } else {
        // unknown：历史若已确认发送，标 sent 靠轮询等回复；否则保持 unknown + 重试按钮
        if (r.userConfirmed) {
          setLiveMsgs((prev) => prev.map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "sent" as const } : m)));
          void loadRef.current(true);
        } else {
          setLiveMsgs((prev) => prev.map((m) => (m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId) ? { ...m, send_state: "unknown" as const, unknown_exhausted: true } : m)));
        }
      }
    } finally {
      resumeRef.current.delete(clientMsgId);
    }
  };

  // 重连在途轮次的流：收到任一事件即算成功（后续断流由回调里的 handleUnknown 再处理）；
  // 建连失败 / 首事件前断开即算失败，调用方退回轮询。
  const tryReattach = (machine: string, clientMsgId: string, asstMsgId: string, traceId: string): Promise<boolean> =>
    new Promise((resolve) => {
      let settled = false;
      const done = (v: boolean) => {
        if (!settled) {
          settled = true;
          resolve(v);
        }
      };
      const cbs = makeStreamCallbacks(clientMsgId, asstMsgId, traceId, {
        onFirstEvent: () => done(true),
        onBreak: () => {
          if (!settled) done(false);
          else void handleUnknown(clientMsgId, asstMsgId, traceId, "reattach_broke");
        },
      });
      void resumeLiveInput(machine, clientMsgId, cbs);
    });

  // ── v2 失败/未知消息的操作（liveToItems 的重试按钮条目调用；稳定引用经 ref 转发）──
  const retryLiveSend = (cid: string) => {
    const machine = midRef.current;
    const msgs = liveMsgsRef.current;
    const user = msgs.find((m) => m.role === "user" && (m.client_msg_id === cid || m.id === cid));
    if (!machine || !user) return;
    // P0-1：同 cid 重试开启新一代生成，旧的打断挂起标志作废（否则会误标新回复）。
    if (pendingInterruptedRef.current?.clientMsgId === cid) pendingInterruptedRef.current = null;
    if (pendingUnknownRef.current?.clientMsgId === cid) pendingUnknownRef.current = null;
    const text = user.text;
    const now = Date.now();
    const asstMsgId = `live-a-${now}-${Math.random().toString(36).slice(2, 6)}`;
    const traceId = makeTraceId();
    console.debug(`[${traceId}] [${machine}] retry cid=${cid}`);
    // 移除旧的乐观回复占位（同 cid 的 live-a-），用户消息保留、状态回到 sending
    setLiveMsgs((prev) => {
      const next = prev.filter((m) => !(m.role === "assistant" && m.client_msg_id === cid && m.id.startsWith("live-a-")));
      const idx = next.findIndex((m) => m.role === "user" && (m.client_msg_id === cid || m.id === cid));
      const asstMsg: LiveMessage = { id: asstMsgId, role: "assistant", text: "", client_msg_id: cid };
      const out = [...next];
      if (idx >= 0) out.splice(idx + 1, 0, asstMsg);
      else out.push(asstMsg);
      return out.map((m) => (m.role === "user" && (m.client_msg_id === cid || m.id === cid) ? { ...m, send_state: "sending" as const, send_error: undefined, unknown_exhausted: undefined } : m));
    });
    setIsLiveRunning(true);
    const cbs = makeStreamCallbacks(cid, asstMsgId, traceId);
    void sendLiveInput(machine, text, { interrupt: true, client_msg_id: cid, trace_id: traceId, ...cbs });
  };
  const recheckLiveSend = (cid: string) => {
    const msgs = liveMsgsRef.current;
    const user = msgs.find((m) => m.role === "user" && (m.client_msg_id === cid || m.id === cid));
    if (!user) return;
    const asst = [...msgs].reverse().find((m) => m.role === "assistant" && m.client_msg_id === cid);
    void handleUnknown(cid, asst?.id ?? `live-a-${cid}`, user.trace_id ?? makeTraceId(), "manual_recheck");
  };
  const dropLiveSend = (cid: string) => {
    // 只删本地乐观消息（live-u-/live-a-），已确认的真实消息不动
    setLiveMsgs((prev) => prev.filter((m) => !((m.client_msg_id === cid || m.id === cid) && (m.id.startsWith("live-u-") || m.id.startsWith("live-a-")))));
    // P0-1：丢弃本轮消息后挂起标志再无锚点，直接清除（否则空挂 30 秒）。
    if (pendingInterruptedRef.current?.clientMsgId === cid) pendingInterruptedRef.current = null;
    if (pendingUnknownRef.current?.clientMsgId === cid) pendingUnknownRef.current = null;
  };
  const editLiveSend = (text: string, cid: string) => {
    dropLiveSend(cid);
    comp.current?.setText(text);
  };
  const liveHandlersRef = useRef({ retry: retryLiveSend, recheck: recheckLiveSend, edit: editLiveSend, drop: dropLiveSend });
  liveHandlersRef.current = { retry: retryLiveSend, recheck: recheckLiveSend, edit: editLiveSend, drop: dropLiveSend };
  const retryStable = useCallback((cid: string) => liveHandlersRef.current.retry(cid), []);
  const recheckStable = useCallback((cid: string) => liveHandlersRef.current.recheck(cid), []);
  const editStable = useCallback((text: string, cid: string) => liveHandlersRef.current.edit(text, cid), []);
  const dropStable = useCallback((cid: string) => liveHandlersRef.current.drop(cid), []);
  const clickBtn = useCallback((b: string) => {
    const machine = midRef.current;
    if (!machine) return;
    if (clickingRef.current === b) return; // 在途点击不重复触发
    // 点按钮不伪造用户气泡：页面是否出现用户消息由真实 DOM 决定；生成态由服务端 generating 驱动
    const clientMsgId = `live-u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
    clickingRef.current = b;
    setClicking(b);
    setIsLiveRunning(true);
    stick.current = true;
    void clickLiveButton(machine, b, clientMsgId).then((r) => {
      if (clickingRef.current === b) {
        clickingRef.current = null;
        setClicking(null);
      }
      if (r.ok) {
        // v2 点击核验（§2.2.4）：fallback 经消息发送 / 未核验到（含审批按钮 verified:null）时不谎称成功
        if (r.fallback === "send") toast.success(`已点击（经消息发送）：${b}`);
        else if (r.verified === false || r.approval_button) toast.success(`已点击，等待对方响应：${b}`);
        else toast.success(`已点击：${b}`);
      } else {
        setIsLiveRunning(false);
        // 失败必须带具体原因：按后端状态码给人话，再附上后端 detail
        const reason = r.status === 504 ? "对方忙，点击已超时" : r.status === 404 ? "没找到这个按钮" : r.status === 502 ? "守护进程无响应" : "点击执行出错";
        toast.error(r.error ? `${reason}：${r.error}` : reason);
      }
      void loadRef.current(true);
    });
  }, []);
  const liveCache = useRef<LiveItemCache>(new Map());
  useEffect(() => { liveCache.current = new Map(); }, [mid]);
  const liveItems = useMemo(() => {
    if (!isLive || liveMsgs.length === 0) return null;
    return liveToItems(liveMsgs, { mid, root, running: isLiveRunning, click: clickBtn, cache: liveCache.current, clicking, retry: retryStable, recheck: recheckStable, edit: editStable, drop: dropStable, approvalAt });
  }, [isLive, liveMsgs, isLiveRunning, mid, root, clickBtn, clicking, approvalAt, retryStable, recheckStable, editStable, dropStable]);
  const dbItems = useMemo(() => (th ? buildItems(th) : []), [th]);
  // v2 空状态：live 成功拉过且确实 0 条时显示「还没有消息」（与加载中 / 拉取失败区分开）
  const showLiveEmpty = isLive && liveHasLoaded && liveMsgs.length === 0 && pollFail < POLL_FAIL_DOWN;
  // 透传：拿到过 live（含保温缓存）就只显示 live；冷启动还没拉到时先显示 DB 历史（轮次线/回执/排队卡由 ctx.passthrough 隐藏）
  const items = showLiveEmpty ? [] : (liveItems ?? dbItems);
  const files = useMemo(() => (th ? filesOf(th) : new Map()), [th]);
  // 待答决策卡：固定在会话顶部，不折叠、不随长输出滚走（decfix 同款）；原位置只留指引行
  const now = useNow(15000);
  const pins = useMemo(() => (th ? openDecisions(th, now) : []), [th, now]);
  const pinKeys = useMemo(() => new Set(pins.map((p) => p.turn.id + "\u0000" + p.d.qid)), [pins]);
  const pinBox = useRef<HTMLDivElement>(null);
  const jumpTo = useCallback((qid: string) => {
    const box = pinBox.current;
    if (!box) return;
    box.scrollIntoView({ block: "nearest" });
    const card = box.querySelector<HTMLElement>(`[data-decision="${CSS.escape(qid)}"]`) ?? box;
    card.scrollIntoView({ block: "nearest" });
    card.querySelector<HTMLElement>("button:not([disabled]), input:not([disabled])")?.focus();
  }, []);
  const ctx: Ctx = useMemo(() => ({ thread: threadId, name: names.name, pickup: (id: string) => pickupText(names.get(id)), files, raw: !md, jumpTo, pinned: pinKeys, passthrough: (id: string) => !!names.get(id)?.passthrough }), [threadId, names, files, md, jumpTo, pinKeys]);
  const title = row?.title || root?.title || "会话";
  // 乐观气泡与服务端回推的同一条消息不重复显示（SSE 往往比 POST 响应先到；直通模式下由真实消息流全权驱动）
  const shown = useMemo(() => {
    if (isLive && liveItems) return [];
    const mine = th ? turnList.flatMap((t: ThreadTurn) => t.events.filter((e: DEvent) => e.kind === "user")) : [];
    const used = new Set<number>();
    return (pending ?? []).filter((p) => {
      const hit = mine.find((e) => !used.has(e.id) && e.id > (p.after ?? 0) && e.text === p.text);
      if (hit && p.state === "sending") { used.add(hit.id); return false; }
      return true;
    });
  }, [pending, th, isLive, liveItems]);
  const count = items.length + shown.length;
  // 长会话虚拟化：行 = 条目 + 乐观气泡 + 正在输入指示；chat 模式锚定末尾、追加自动跟随（TanStack Virtual）
  const typingOn = shown.some((p) => p.state === "sending") && !items.some((it) => it.t === "typing");
  type Row = { key: string; it?: Item; p?: (typeof shown)[number]; typing?: boolean; first: boolean };
  const vrows = useMemo<Row[]>(() => {
    const flags = firstFlags(items, ctx);
    const out: Row[] = items.map((it, i) => ({ key: it.k, it, first: flags[i] ?? true }));
    shown.forEach((p, i) => out.push({ key: p.key, p, first: i === 0 }));
    if (typingOn) out.push({ key: "__typing", typing: true, first: false });
    return out;
  }, [items, shown, typingOn, ctx]);
  // 滞回：>50 开、<40 才关，避免带按钮的 live 消息在阈值附近来回切换整列渲染 / 虚拟列表（会丢滚动位置）
  const vOnRef = useRef(false);
  const virtualOn = vrows.length > 50 || (vOnRef.current && vrows.length >= 40);
  vOnRef.current = virtualOn;
  // 尾部签名：最后一行变高（流式输出、按钮出现）时用来继续贴底；虚拟模式下 ResizeObserver 贴底是关的，followOnAppend 也只管新增行
  const tail = vrows[vrows.length - 1];
  const tailSig = tail ? `${tail.key}:${tail.it && "text" in tail.it ? tail.it.text.length : 0}` : "";
  const v = useVirtualizer({ count: vrows.length, getScrollElement: () => body.current, estimateSize: () => 160, overscan: 8, anchorTo: "end", followOnAppend: "auto", initialOffset: () => (body.current?.scrollHeight ? body.current.scrollHeight - body.current.clientHeight : Math.max(0, vrows.length * 160 - 800)), getItemKey: (i) => vrows[i]?.key ?? String(i), enabled: virtualOn });
  const vRef = useRef(v); vRef.current = v;

  // 加载更早：按最老已载轮次往前翻一页并入窗口，回来后恢复阅读位置（不把人拽走）
  const [loadingOlder, setLoadingOlder] = useState(false);
  const prependRef = useRef<{ h: number; key: string } | null>(null);
  const loadOlder = useCallback(async () => {
    if (!th?.has_more || loadingOlder) return;
    const oldest = th.turns[0];
    if (!oldest) return;
    const el = body.current;
    if (el) prependRef.current = { h: el.scrollHeight, key: vrows[0]?.key ?? "" };
    setLoadingOlder(true);
    try {
      const page = await api.thread(threadId, { before: oldest.id, tail: 10 });
      qc.setQueryData<Thread>(qk.thread(tid), (prev) => (prev ? mergeThreadWindow(prev, page) : page));
    } catch { toast.error("更早的消息没拉下来，再试一次"); prependRef.current = null; }
    finally { setLoadingOlder(false); }
  }, [th, loadingOlder, threadId, tid, qc, vrows]);
  useLayoutEffect(() => {
    const p = prependRef.current;
    if (!p) return;
    prependRef.current = null;
    const el = body.current;
    if (!el) return;
    if (virtualOn) {
      const idx = vrows.findIndex((r) => r.key === p.key);
      if (idx > 0) { vRef.current.scrollToIndex(idx, { align: "start" }); return; }
    }
    el.scrollTop += el.scrollHeight - p.h;
  }, [th, vrows, virtualOn]);

  const inner = useRef<HTMLDivElement>(null);
  // 跟随到底：刚打开 / 本来就在底部 → 滚到底；否则记「新消息」数
  const lastKey = useRef("");
  const lastCount = useRef(0);
  useLayoutEffect(() => {
    const el = body.current;
    if (!el || !th) return;
    const fresh = lastKey.current !== threadId;
    if (fresh || stick.current || nearBottom(el) || pending?.some((p) => p.state === "sending")) {
      if (virtualOn) vRef.current.scrollToEnd(); else el.scrollTop = el.scrollHeight;
      stick.current = true;
      setUnseen(0);
    } else if (count > lastCount.current) {
      // 先算好增量：updater 是延后执行的，那时 lastCount 已被下面改成 count（曾导致「N 条新消息」永远是 0）
      const add = count - lastCount.current;
      setUnseen((n) => n + add);
    }
    lastKey.current = threadId;
    lastCount.current = count;
  }, [count, th, threadId, pending]);
  // 也覆盖「中途跨过阈值」：虚拟器刚启用时会把内部偏移 0 写回容器（视口甩到顶），同一提交里这里再贴回末尾；scroll 事件异步到达时已在底部，贴底不丢
  useLayoutEffect(() => {
    if (!virtualOn || !stick.current || !tailSig) return;
    vRef.current.scrollToEnd();
  }, [tailSig, virtualOn]);
  // 贴底：在底部时内容变高（图片加载、卡片展开、流式输出）继续贴着底
  const onScroll = useCallback(() => { const el = body.current; if (!el) return; stick.current = nearBottom(el, 40); if (stick.current) setUnseen(0); }, []);
  useEffect(() => {
    const el = body.current, c = inner.current;
    if (!el || !c || virtualOn || typeof ResizeObserver === "undefined") return;
    const ro = new ResizeObserver(() => { if (stick.current) el.scrollTop = el.scrollHeight; });
    ro.observe(c);
    return () => ro.disconnect();
  }, [th != null, virtualOn]);
  // 已读：会话在前台可见就记下游标（未读数、标签页标题都靠它）
  useEffect(() => {
    if (!th) return;
    const mark = () => { if (!document.hidden) markSeen(threadId, Math.max(th.cursor, row?.cursor ?? 0)); };
    mark();
    document.addEventListener("visibilitychange", mark);
    return () => document.removeEventListener("visibilitychange", mark);
  }, [th, threadId, row?.cursor, markSeen]);

  if (q.isError) {
    const e = q.error;
    const notFound = e instanceof ApiError && e.status === 404;
    return (
      <div className="flex h-full flex-col">
        <MobileBack onBack={() => nav("/")} />
        <Empty className="flex-1" icon={<FileText />} title={notFound ? "会话不存在" : "会话加载失败"}
          sub={notFound ? "可能已被删除或从未创建" : e.message}
          action={<Button onClick={() => void q.refetch()}><RotateCw />重试</Button>} />
      </div>
    );
  }
  // 双渲染修复：live 机器缓存过期时不渲染旧快照——首轮询返回前显示骨架，
  // 只渲染一次新鲜列表（旧行为：先刷过期快照，首轮询再整体覆盖，即「刷两次」）。
  // 首轮询失败即退回 DB 历史 + 横幅（pollFail>0），避免 daemon 故障时骨架无限期挂着。
  // v2：live 机器的骨架不再死等 DB 会话——live 历史先到（哪怕 0 条）就先渲染。
  const liveAwaitingFirst = isLive && liveMsgs.length === 0 && !liveHasLoaded && pollFail === 0;
  if ((!th && !isLive) || liveAwaitingFirst) return <ThreadSkeleton />;
  const canRetry = latest && (latest.status === "failed" || latest.status === "cancelled");
  const deleted = !!row?.deleted;
  const archived = !!row?.archived;
  const send = async (text: string, files?: File[]) => {
    if (isLive && mid) {
      // 附件：先挂到本会话最近一轮上传（得到 file id），再随 /live/input 交给网关；任一失败就不发，内容退回输入框
      let attachIds: string[] = [];
      if (files?.length) {
        const turnId = latest?.id ?? root?.id;
        if (!turnId) { toast.error("附件上传失败：会话还没有轮次，无法挂附件"); return false; }
        let cur = "";
        try {
          for (const f of files) {
            cur = f.name;
            const r = await api.uploadImage(turnId, f);
            const id = typeof r.id === "string" ? r.id : "";
            if (!id) throw new Error("服务端未返回文件 id");
            attachIds.push(id);
          }
        } catch (e) {
          toast.error(`附件 ${cur} 上传失败，消息未发送`, { description: (e instanceof Error ? e.message : String(e)) + "。文字和文件已放回输入框" });
          return false;
        }
      }
      // 纯附件：配文交给网页（网页里能看到文件名）；有正文时气泡下方另列文件名
      const fileNames = files?.length && text ? files.map((f) => f.name) : [];
      if (files?.length && !text) text = filesCaption(files);
      const now = Date.now();
      const clientMsgId = `live-u-${now}-${Math.random().toString(36).slice(2, 6)}`;
      // P0-1 / unknown：新一轮发送开始，上一轮的挂起标志作废（用户已进入新轮次）。
      pendingInterruptedRef.current = null;
      pendingUnknownRef.current = null;
      const asstMsgId = `live-a-${now}-${Math.random().toString(36).slice(2, 6)}`;
      const traceId = makeTraceId();
      // v2：乐观气泡标 sending（不是 sent）——只有 daemon 的 sent 回执才能标 sent（§2.2.1）
      const userMsg: LiveMessage = { id: clientMsgId, role: "user", text, client_msg_id: clientMsgId, sent_at: now, send_state: "sending", trace_id: traceId, ...(fileNames.length ? { files: fileNames } : {}) };
      const asstMsg: LiveMessage = { id: asstMsgId, role: "assistant", text: "", client_msg_id: clientMsgId };
      setLiveMsgs((prev) => [...prev, userMsg, asstMsg]);
      setIsLiveRunning(true);
      stick.current = true;
      anchorRef.current = null; // 发送即贴底，锚点作废
      if (virtualOn) vRef.current.scrollToEnd(); else if (body.current) body.current.scrollTop = body.current.scrollHeight;
      console.debug(`[${traceId}] [${mid}] send cid=${clientMsgId}`);
      const cbs = makeStreamCallbacks(clientMsgId, asstMsgId, traceId);
      void sendLiveInput(mid, text, {
        interrupt: true,
        client_msg_id: clientMsgId,
        trace_id: traceId,
        attachments: attachIds,
        ...cbs,
      });
      return true;
    }
    // 若当前正在流式生成且用户发送新消息：主动打断前序生成，直接发送新消息
    if (running && mid) void interruptLiveGeneration(mid);
    void sendMessage(qc, threadId, text, undefined, files);
    return true;
  };

  const copyAll = async () => { const full = await api.thread(threadId).catch(() => th); if (!full) return; const how = await copyText(threadText(full, names.name), "整段会话"); if (how !== "manual") toast.success("整段会话已复制"); };
  const running = latest?.status === "running";
  const activeBusy = isLive ? isLiveRunning : running;
  const interrupt = async () => {
    if (liveRafRef.current !== null) {
      if (typeof cancelAnimationFrame !== "undefined") cancelAnimationFrame(liveRafRef.current);
      else clearTimeout(liveRafRef.current);
      liveRafRef.current = null;
    }
    if (mid) void interruptLiveGeneration(mid);
    if (isLive) {
      // P0-2(a)：这里不直接重置 isLiveRunning——同步重置会让轮询 effect 重跑，
      // seq 校验丢弃 stop 前发起的在途轮询（E3：2124ms 的结果整单丢弃）。
      // 改由 interrupted 事件回调（已有 setIsLiveRunning(false)）或下一次轮询
      // 的 generating=false 驱动；+500ms 强制刷新因此落在当前 effect 上。
      // 未选 (b)（seq 校验容忍本代内请求）：陈旧轮询结果可能覆盖更新的状态，
      // 合并时序风险高于收益。残留窗口：interrupted 回调自身的翻转仍可能孤儿化
      // 极慢的轮询，但回调的 +500ms 刷新落在新 effect 上会重拉，P0-1 挂起标志兜底备注。
      setTimeout(() => void loadRef.current(true), 500);
    }
    if (latest && running) void cancelTurn(qc, threadId, latest.id, title);
  };
  const d = latest ? (running ? dur(latest.started_at || latest.claimed_at, null) : latest.finished_at ? dur(latest.started_at || latest.claimed_at || latest.created_at, latest.finished_at) : "") : "";
  const typingRow = (
    <div className="msg-in flex gap-2.5 mt-4">
      <div className="w-7 shrink-0"><Avatar id={mid} name={names.name(mid)} size="sm" /></div>
      <div className="rounded-2xl rounded-tl-md border border-line bg-panel px-3.5 py-2.5 shadow-xs">
        <span className="typing" role="status" aria-label={names.name(mid) + " 正在输入"}>
          <i /><i /><i />
        </span>
      </div>
    </div>
  );
  const renderRow = (row: Row) => {
    if (row.it) return <ItemView it={row.it} first={row.first} ctx={ctx} depth={0} />;
    if (row.p) {
      const p = row.p;
      return (
        <MeBubble text={p.text} at={p.at} first={row.first} pending={p}
          onRetry={() => void sendMessage(qc, threadId, p.text, p.key)} onDrop={() => updPending(threadId, p.key, null)}
          onEdit={() => { updPending(threadId, p.key, null); comp.current?.setText(p.text); }} />
      );
    }
    return typingRow;
  };

  return (
    <div className="flex h-full min-h-0 flex-col">
      <header className="flex h-14 shrink-0 items-center gap-2 border-b border-line bg-bg/85 px-2 backdrop-blur-xl md:gap-3 md:px-4">
        <IconBtn label="返回" className="md:hidden" onClick={() => nav(mid ? `/m/${encodeURIComponent(mid)}` : "/")}><ChevronLeft /></IconBtn>
        <span className="shrink-0" aria-hidden="true"><Avatar id={mid} name={names.name(mid)} st={m ? st.dot : null} /></span>
        <div className="min-w-0 flex-1">
          <div className="flex items-center gap-2">
            <h1 className="truncate text-title font-semibold tracking-tight" title={title}>{title}</h1>
            {row?.pinned ? <Pin className="size-3.5 shrink-0 text-accent-ink" aria-label="已置顶" /> : null}
          </div>
          <div className="flex items-center gap-1.5 truncate text-body-sm text-muted">
            <button type="button" onClick={() => mid && nav(`/m/${encodeURIComponent(mid)}/info`)} title="机器详情" className="-my-3.5 inline-flex min-h-11 min-w-11 items-center truncate rounded hover:text-fg hover:underline md:my-0 md:min-h-0 md:min-w-0">{names.name(mid)}</button><span>·</span><span>{!m ? "不在机器列表" : st.label}</span>
            {isLive ? (
              <><span>·</span><Pill tone={pollFail >= POLL_FAIL_DOWN ? "bad" : pollFail >= POLL_FAIL_DEGRADED ? "warn" : "running"} className="h-[18px]"><Dot s={pollFail >= POLL_FAIL_DOWN ? "failed" : pollFail >= POLL_FAIL_DEGRADED ? "queued" : "running"} pulse={activeBusy && pollFail < POLL_FAIL_DEGRADED} className="size-1.5" />{pollFail >= POLL_FAIL_DOWN ? "已断开" : pollFail >= POLL_FAIL_DEGRADED ? "连接不稳定" : activeBusy ? "正在回复" : liveItems ? "全双工直通" : "连接网页中…"}</Pill></>
            ) : (
              <>
                {latest ? <><span>·</span><Pill tone={latest.status} className="h-[18px]"><Dot s={latest.status} pulse={running} className="size-1.5" />{STATUS[latest.status]}</Pill></> : null}
                {d ? <span className="tnum hidden sm:inline">· {running ? "已跑 " : "用时 "}{d}</span> : null}
                {main.length > 1 ? <span className="hidden sm:inline">· {main.length} 轮</span> : null}
              </>
            )}
          </div>
        </div>
        <div className="flex items-center gap-0.5">
          {canRetry ? <Button v="default" s="sm" className="hidden sm:inline-flex" onClick={() => void retryTurn(qc, threadId, latest.id)}><RotateCcw />重试</Button> : null}
          <IconBtn label="实时浏览器视口" aria-pressed={viewportOpen} onClick={() => setViewportOpen((v) => !v)} className="hidden sm:inline-flex"><Camera /></IconBtn>
          <IconBtn label={md ? "看原文（当前 Markdown 渲染）" : "按 Markdown 渲染（当前原文）"} aria-pressed={!md} onClick={toggleMd} className="hidden sm:inline-flex"><FileText /></IconBtn>
          <IconBtn label="复制整段会话" onClick={() => void copyAll()} className="hidden sm:inline-flex"><Copy /></IconBtn>
          <Menu trigger={<Button v="ghost" s="icon" aria-label="更多操作"><MoreHorizontal /></Button>} items={[
            { label: "改标题", icon: <Pencil />, onSelect: () => setRenaming(title) },
            { label: row?.pinned ? "取消置顶" : "置顶", icon: row?.pinned ? <PinOff /> : <Pin />, onSelect: () => void pinThread(qc, threadId, !row?.pinned) },
            { label: `给 ${names.name(mid)} 开新会话`, icon: <SquarePen />, onSelect: () => nav(`/m/${encodeURIComponent(mid)}/new`), hidden: !m?.registered },
            "sep",
            { label: "重试", icon: <RotateCcw />, onSelect: () => void retryTurn(qc, threadId, latest!.id), hidden: !canRetry },
            { label: md ? "看原文" : "Markdown 渲染", icon: <FileText />, onSelect: toggleMd },
            { label: "复制整段会话", icon: <Copy />, onSelect: () => void copyAll() },
            { label: "导出 Markdown", icon: <Download />, onSelect: () => void exportThread(threadId, title) },
            "sep",
            { label: "关闭会话", icon: <Archive />, onSelect: () => void closeThread(qc, threadId), hidden: archived || deleted },
            { label: "重开会话", icon: <ArchiveRestore />, onSelect: () => void reopenThread(qc, threadId), hidden: !archived || deleted },
            { label: "删除会话", icon: <Trash2 />, danger: true, onSelect: () => void deleteThread(qc, threadId, title), hidden: deleted },
            { label: "恢复会话", icon: <Undo2 />, onSelect: () => void restoreThread(qc, threadId), hidden: !deleted },
          ]} />
        </div>
      </header>
      {viewportOpen ? (
        <Suspense fallback={null}>
          <LiveViewport isOpen={viewportOpen} onClose={() => setViewportOpen(false)} machineId={mid} />
        </Suspense>
      ) : null}
      {deleted || archived ? (
        <div className="flex items-center gap-2 border-b border-line bg-warn-soft/60 px-4 py-1.5 text-body-sm text-fg-2">
          {deleted ? <Trash2 className="size-3.5" /> : <Archive className="size-3.5" />}<span className="flex-1">{deleted ? "这个会话已删除（7 天内可恢复）" : "这个会话已关闭；发消息会自动在同一会话继续"}</span>
          <Button s="sm" onClick={() => void (deleted ? restoreThread(qc, threadId) : reopenThread(qc, threadId))}>{deleted ? "恢复" : "重开"}</Button>
        </div>
      ) : null}
      {isLive && pollFail >= POLL_FAIL_DOWN ? (
        <div role="alert" className="flex items-center gap-2 border-b border-line bg-bad-soft/60 px-4 py-1.5 text-body-sm text-fg-2">
          <AlertTriangle className="size-3.5" /><span className="flex-1">已断开{lastSyncAt ? `，最后同步于 ${clockS(lastSyncAt)}` : ""}</span>
          <Button s="sm" onClick={() => void loadRef.current(true)}>重试</Button>
        </div>
      ) : null}
      {isLive && mid ? <BoxDeadlineBar machineId={mid} /> : null}
      {pins.length ? (
        <div ref={pinBox} role="region" aria-label={`待你决定 ${pins.length} 项`} data-pinbox
          className="scroll-thin max-h-[45vh] shrink-0 overflow-y-auto border-b border-line bg-panel-2 px-3 py-3 md:px-6">
          <div className="mx-auto flex max-w-[860px] flex-col gap-2">
            {pins.map((p) => <DecisionCard key={p.k} pinned thread={threadId} turn={p.turn} d={p.d} state={p.state} at={p.at} reason={p.reason} from={decisionFrom(p, names.name)} />)}
          </div>
        </div>
      ) : null}
      <div className="relative min-h-0 flex-1">
        <div ref={body} onScroll={onScroll} role="log" aria-live="polite" aria-relevant="additions" aria-label="会话消息" className="scroll-thin h-full overflow-y-auto px-3 pt-2 pb-6 md:px-6">
          <div ref={inner} className="mx-auto max-w-[860px]">
            {th?.has_more ? (
              <div className="flex justify-center pt-1 pb-2">
                <Button v="ghost" s="sm" disabled={loadingOlder} onClick={() => void loadOlder()}>{loadingOlder ? "加载中…" : "加载更早的消息"}</Button>
              </div>
            ) : null}
            {showLiveEmpty ? (
              <Empty icon={<MessageSquare />} title="还没有消息" sub="在下面发一条开始" />
            ) : virtualOn ? (
              <div className="relative w-full" style={{ height: v.getTotalSize() }}>
                {v.getVirtualItems().map((vi) => {
                  const row = vrows[vi.index];
                  if (!row) return null;
                  return (
                    <div key={vi.key} data-index={vi.index} data-row-key={row.key} ref={v.measureElement} className="absolute left-0 top-0 w-full flow-root" style={{ transform: `translateY(${vi.start}px)` }}>
                      {renderRow(row)}
                    </div>
                  );
                })}
              </div>
            ) : (
              <>
                <ItemList items={items} ctx={ctx} rowKey={(it) => it.k} />
                {shown.map((p, i) => (
                  <MeBubble key={p.key} text={p.text} at={p.at} first={i === 0} pending={p}
                    onRetry={() => void sendMessage(qc, threadId, p.text, p.key)} onDrop={() => updPending(threadId, p.key, null)}
                    onEdit={() => { updPending(threadId, p.key, null); comp.current?.setText(p.text); }} />
                ))}
                {typingOn ? typingRow : null}
              </>
            )}
          </div>
        </div>
        {unseen > 0 ? (
          <button type="button" onClick={() => { if (virtualOn) v.scrollToEnd({ behavior: "smooth" }); else { const el = body.current; if (el) el.scrollTo({ top: el.scrollHeight, behavior: "smooth" }); } setUnseen(0); }}
            className="tap msg-in absolute bottom-3 left-1/2 inline-flex h-8 -translate-x-1/2 items-center gap-1.5 rounded-full border border-line-2 bg-panel px-3 text-body-sm font-medium shadow-pop transition-colors duration-[var(--dur-1)] hover:bg-hover">
            <ArrowDown className="size-3.5" />{unseen} 条新消息
          </button>
        ) : null}
      </div>
      <Composer ref={comp} draftKey={"t:" + threadId} max={8000} onSend={send} busy={activeBusy} onInterrupt={interrupt} disabled={deleted || (!m?.registered && !!m)}
        disabledHint={deleted ? "会话已删除，恢复后才能继续" : "这台机器已注销，不能继续这个会话"}
        placeholder={`在这个会话里继续和 ${names.name(mid)} 说…（Enter 发送，Shift+Enter 换行）`}
        hint={isLive ? (activeBusy ? "正在回复中…（Enter 打断并发送，或点击停止）" : "Enter 发送，Shift+Enter 换行") : (running ? "正在回复中…（Enter 打断并发送，或点击停止）" : latest?.status === "queued" ? "上一条仍在排队中" : "Enter 发送，Shift+Enter 换行")} />
      <Dialog open={renaming != null} onOpenChange={(v) => { if (!v) setRenaming(null); }} title="改会话标题" desc="留空恢复自动标题；最多 80 字。">
        <form onSubmit={(e) => { e.preventDefault(); void renameThread(qc, threadId, (renaming ?? "").trim()); setRenaming(null); }} className="space-y-3">
          <Input s="lg" autoFocus value={renaming ?? ""} maxLength={80} onChange={(e) => setRenaming(e.target.value)} aria-label="会话标题" />
          <div className="flex justify-end gap-2"><Button onClick={() => setRenaming(null)}>取消</Button><Button type="submit" v="primary">保存</Button></div>
        </form>
      </Dialog>
    </div>
  );
}

export function MobileBack({ onBack }: { onBack: () => void }) {
  return <div className="flex h-12 items-center border-b border-line px-2 md:hidden"><IconBtn label="返回" onClick={onBack}><ChevronLeft /></IconBtn></div>;
}
