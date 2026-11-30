import { memo, useCallback, useMemo, useRef, useState, type ReactNode } from "react";
import { lazyModule } from "@/components/ui/lazy";
import { Link, useNavigate, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { Archive, ArchiveRestore, CheckCheck, ChevronRight, Globe, GitBranch, Inbox, Layers, MoreHorizontal, Pencil, Pin, PinOff, RefreshCw, SquarePen, Trash2, Undo2 } from "lucide-react";
import type { ThreadRow, UiState } from "@/lib/types";
import { byMachine, group, isUnread, matches, uiStateOf, unreadCount } from "@/lib/sessions";
import { useLiveCtx } from "@/data/liveUnread";
import { useLive } from "@/store/live";
import { ago } from "@/lib/time";
import { cn } from "@/lib/util";
import { prefetchThread, useNames, useThreads } from "@/data/queries";
import { closeThread, deleteThread, pinThread, renameThread, reopenThread, restoreThread } from "@/data/actions";
import { useUI } from "@/store/ui";
import { Avatar, Dot, Empty, Skel } from "@/components/ui/misc";
import { Button, IconBtn } from "@/components/ui/button";
import { Menu, RowContextMenu, type MenuItem } from "@/components/ui/menu";
import { Dialog } from "@/components/ui/dialog";
import { Input, SearchField } from "@/components/ui/input";
import { usePullRefresh, useSwipe } from "./gestures";

function rowMenu(qc: ReturnType<typeof useQueryClient>, r: ThreadRow, rename: () => void): (MenuItem | "sep")[] {
  return [
    { label: r.pinned ? "取消置顶" : "置顶", icon: r.pinned ? <PinOff /> : <Pin />, onSelect: () => void pinThread(qc, r.thread_id, !r.pinned), hidden: r.deleted },
    { label: "改标题", icon: <Pencil />, onSelect: rename, hidden: r.deleted },
    "sep",
    { label: "关闭", icon: <Archive />, onSelect: () => void closeThread(qc, r.thread_id), hidden: r.archived || r.deleted },
    { label: "重开", icon: <ArchiveRestore />, onSelect: () => void reopenThread(qc, r.thread_id), hidden: !r.archived || r.deleted },
    { label: "删除", icon: <Trash2 />, danger: true, onSelect: () => void deleteThread(qc, r.thread_id, r.title), hidden: r.deleted },
    { label: "恢复", icon: <Undo2 />, onSelect: () => void restoreThread(qc, r.thread_id), hidden: !r.deleted || r.restorable === false },
  ];
}

// 服务端 ui_state → 行内状态点 / chip；idle 不出 chip，只留灰点。
const DOT: Record<UiState, string> = { needs_you: "awaiting", working: "running", error: "failed", idle: "idle" };
const CHIP: Record<UiState, { label: string; cls: string } | null> = {
  needs_you: { label: "需要你", cls: "bg-accent-soft text-accent-ink" },
  working: { label: "工作中", cls: "bg-run-soft text-run-ink" },
  error: { label: "异常", cls: "bg-bad-soft text-bad-ink" },
  idle: null,
};
/** 超过这个行数改用虚拟滚动（TanStack Virtual）：只渲染可见区 ± overscan，几百个会话也不卡。 */
export const VIRTUAL_MIN = 80;

const Row = memo(function Row({ r, active, unread, showAv, onRename }: { r: ThreadRow; active: boolean; unread: boolean; showAv: boolean; onRename: (r: ThreadRow) => void }) {
  const qc = useQueryClient();
  const names = useNames();
  const sw = useSwipe();
  const nm = names.name(r.machine_id);
  const us = uiStateOf(r);
  const chip = CHIP[us];
  const items = rowMenu(qc, r, () => onRename(r));
  return (
    <RowContextMenu items={items}>
    <div className="relative overflow-hidden" data-row={r.thread_id}>
      {/* 手机左滑露出的操作 */}
      <div className="absolute inset-y-0 right-0 flex md:hidden" aria-hidden={!sw.open}>
        <button type="button" tabIndex={sw.open ? 0 : -1} onClick={() => { sw.close(); void pinThread(qc, r.thread_id, !r.pinned); }} className="flex w-16 flex-col items-center justify-center gap-0.5 bg-accent text-caption font-medium text-accent-fg">{r.pinned ? <PinOff className="size-4" /> : <Pin className="size-4" />}{r.pinned ? "取消" : "置顶"}</button>
        {r.archived || r.deleted ? null : <button type="button" tabIndex={sw.open ? 0 : -1} onClick={() => { sw.close(); void closeThread(qc, r.thread_id); }} className="flex w-16 flex-col items-center justify-center gap-0.5 bg-warn text-caption font-medium text-warn-fg"><Archive className="size-4" />关闭</button>}
        {r.deleted ? null : <button type="button" tabIndex={sw.open ? 0 : -1} onClick={() => { sw.close(); void deleteThread(qc, r.thread_id, r.title); }} className="flex w-16 flex-col items-center justify-center gap-0.5 bg-bad text-caption font-medium text-bad-fg"><Trash2 className="size-4" />删除</button>}
      </div>
      <div {...sw.bind} style={sw.style} className="group relative bg-panel md:px-1.5 md:py-px">
        <Link to={`/t/${encodeURIComponent(r.thread_id)}`} aria-current={active ? "page" : undefined}
          onMouseEnter={() => prefetchThread(qc, r.thread_id, r.machine_id)}
          onTouchStart={() => prefetchThread(qc, r.thread_id, r.machine_id)}
          onClick={(e) => { sw.guard(e); useUI.getState().markSeen(r.thread_id, r.cursor); }}
          className={cn("tap relative flex gap-2.5 px-3 py-2.5 outline-none transition-colors duration-[var(--dur-1)] hover:bg-hover focus-visible:bg-hover focus-visible:shadow-[inset_0_0_0_2px_var(--accent)] md:rounded-lg md:px-2.5 md:py-2", active && "bg-active hover:bg-active")}>
          {active ? <span aria-hidden className="absolute inset-y-2 left-0 w-[3px] rounded-r-full bg-accent md:-left-1.5" /> : null}
          {showAv ? <span className="pt-0.5"><Avatar id={r.machine_id} name={nm} size="sm" /></span> : <span className="mt-[7px] flex w-2 justify-center"><Dot s={DOT[us]} pulse={us === "working"} /></span>}
          <span className="min-w-0 flex-1">
            <span className="flex items-center gap-1.5">
              <span className={cn("min-w-0 flex-1 truncate text-body-lg leading-5", unread ? "font-semibold text-fg" : "font-medium text-fg-2")} title={r.title}>{r.title}</span>
              <time className={cn("tnum shrink-0 text-caption", unread ? "font-medium text-accent-ink" : "text-faint")}>{ago(r.last_activity)}</time>
            </span>
            <span className="mt-0.5 flex items-center gap-1.5 text-body-sm text-muted">
              {showAv ? <Dot s={DOT[us]} pulse={us === "working"} className="size-1.5" /> : null}
              <span className="min-w-0 flex-1 truncate">{showAv ? nm + " · " : ""}{r.preview?.text ?? "—"}</span>
              {chip ? (
                <span data-testid="state-chip" title={r.reason || chip.label}
                  className={cn("shrink-0 rounded-full px-1.5 text-caption leading-[18px] font-medium", chip.cls)}>
                  {chip.label}
                </span>
              ) : null}
              {r.relay ? <Globe className="size-3.5 shrink-0 text-hark-ink" aria-label="含 Hark 中继" /> : r.children ? <GitBranch className="size-3.5 shrink-0 text-faint" aria-label={`${r.children} 个子会话`} /> : null}
              {r.pinned ? <Pin className="size-3 shrink-0 text-accent-ink" aria-label="已置顶" /> : null}
              {unread ? <span className="size-2 shrink-0 rounded-full bg-accent" aria-label="未读" /> : null}
            </span>
          </span>
        </Link>
        <div className="absolute top-2 right-3 hidden rounded-md bg-panel shadow-sm group-focus-within:block group-hover:block [@media(pointer:coarse)]:!hidden">
          <Menu trigger={<Button v="default" s="iconSm" className="size-6 [&_svg]:size-3.5" aria-label={`会话 ${r.title} 的操作`}><MoreHorizontal /></Button>} items={items} />
        </div>
      </div>
    </div>
    </RowContextMenu>
  );
});

function SectionHead({ label, count, open, onToggle, sticky = true }: { label: ReactNode; count: number; open: boolean; onToggle: () => void; sticky?: boolean }) {
  return (
    <h3 className={cn("z-[1] flex h-8 items-center gap-1 bg-panel/90 px-3 text-caption font-medium text-faint backdrop-blur-md", sticky && "sticky top-0")}>
      <button type="button" className="tap -ml-1 inline-flex min-w-0 items-center gap-1 rounded-md px-1 py-0.5 outline-none hover:text-fg focus-visible:shadow-[var(--ring)]" onClick={onToggle} aria-expanded={open}>
        <ChevronRight className={cn("size-3.5 shrink-0 transition-transform duration-[var(--dur-1)]", open && "rotate-90")} />{label}
      </button>
      <span className="tnum ml-0.5 text-faint/80">{count}</span><span className="flex-1" />
    </h3>
  );
}

export function SessionList({ mid }: { mid?: string }) {
  const { tid } = useParams();
  const nav = useNavigate();
  const qc = useQueryClient();
  const names = useNames();
  const seen = useUI((s) => s.seen);
  const lu = useLiveCtx();
  const [q, setQ] = useState("");
  const [unreadOnly, setUnreadOnly] = useState(false);
  const [mode, setMode] = useState<"flat" | "machine">("flat");
  const [showClosed, setShowClosed] = useState(false);
  const [rename, setRename] = useState<ThreadRow | null>(null);
  const [title, setTitle] = useState("");
  const live = useThreads();
  const more = useThreads(showClosed ? "archived,deleted" : "");
  const scroller = useRef<HTMLDivElement>(null);
  const pull = usePullRefresh(scroller, () => qc.invalidateQueries({ queryKey: ["threads"] }));
  const all = useMemo(() => {
    const base = live.data ?? [];
    const extra = showClosed ? (more.data ?? []).filter((r) => r.archived || r.deleted) : [];
    const ids = new Set(base.map((r) => r.thread_id));
    return [...base, ...extra.filter((r) => !ids.has(r.thread_id))];
  }, [live.data, more.data, showClosed]);

  const unreadTotal = useMemo(() => unreadCount(all, seen, undefined, lu), [all, seen, lu]);

  const rows = useMemo(() => all.filter((r) => {
    if (mid && r.machine_id !== mid) return false;
    if (!showClosed && (r.archived || r.deleted)) return false;
    if (!matches(r, q, names.name)) return false;
    if (unreadOnly && !isUnread(r, seen, lu)) return false;
    return true;
  }), [all, mid, showClosed, q, unreadOnly, seen, lu, names.name]);

  const groups = useMemo(() => group(rows), [rows]);
  // 分组折叠状态提到列表层（普通渲染与虚拟滚动共用）；「已删除」默认折叠
  const [closed, setClosed] = useState<Set<string>>(() => new Set(["deleted"]));
  const VR = virtualModule.use(rows.length >= VIRTUAL_MIN);
  const toggle = useCallback((id: string) => setClosed((c) => { const n = new Set(c); if (n.has(id)) n.delete(id); else n.add(id); return n; }), []);

  const openRename = (r: ThreadRow) => { setRename(r); setTitle(r.title); };
  const curThread = useMemo(() => {
    for (const k of qc.getQueriesData<{ thread_id: string; turns: { id: string }[] }>({ queryKey: ["thread"] })) if (k[1]?.turns.some((t) => t.id === tid)) return k[1].thread_id;
    return tid;
  }, [qc, tid, live.data]);
  const order = names.list.map((m) => m.id);
  const renderRows = (list: ThreadRow[], av: boolean) => list.map((r) => <Row key={r.thread_id} r={r} active={r.thread_id === curThread} unread={isUnread(r, seen, lu) && r.thread_id !== curThread} showAv={av} onRename={openRename} />);
  const m = mid ? names.get(mid) : undefined;

  return (
    <section className="flex h-full min-h-0 flex-col bg-panel" aria-label="会话列表">
      <div className="space-y-2.5 border-b border-line px-3 pt-3 pb-3">
        <div className="flex h-7 items-center gap-1">
          <h2 className="min-w-0 flex-1 truncate text-title font-semibold tracking-tight">
            {/* 手机顶栏已经写了机器名 / 「全部会话」，这里不再重复 */}
            <span className="text-body font-medium text-muted md:hidden">会话</span><span className="max-md:hidden">{mid ? names.name(mid) : "全部会话"}</span>
            {rows.length ? <span className="tnum ml-1.5 text-body-sm font-normal text-faint max-md:hidden">{rows.length}</span> : null}
          </h2>
          {!mid ? <IconBtn s="iconSm" label={mode === "machine" ? "平铺列表" : "按机器分组"} aria-pressed={mode === "machine"} className={cn(mode === "machine" && "bg-active text-fg")} onClick={() => setMode(mode === "machine" ? "flat" : "machine")}><Layers /></IconBtn> : null}
          <IconBtn s="iconSm" label="全部已读" disabled={!unreadTotal} onClick={() => { useUI.getState().markAllSeen(all.filter((r) => !r.deleted && !r.archived && !lu.pass.has(r.machine_id)).map((r) => ({ thread_id: r.thread_id, cursor: r.cursor }))); useLive.getState().markAllSeen(lu.unread); }}><CheckCheck /></IconBtn>
          <IconBtn s="iconSm" label="刷新" onClick={() => void qc.invalidateQueries({ queryKey: ["threads"] })}><RefreshCw className={cn(live.isFetching && "animate-spin")} /></IconBtn>
          {mid && m?.registered ? <IconBtn s="iconSm" v="primary" label="新会话" kbd="N" className="ml-1" onClick={() => nav(`/m/${encodeURIComponent(mid)}/new`)}><SquarePen /></IconBtn> : null}
        </div>
        <div className="flex items-center gap-1.5">
          <SearchField data-search value={q} onChange={(e) => setQ(e.target.value)} placeholder="搜会话标题 / 内容 / 机器" aria-label="搜会话" wrapClassName="flex-1"
            hint={q ? null : <kbd className="hidden rounded border border-line-2 px-1 font-mono text-caption leading-4 text-faint md:inline">/</kbd>} />
          {unreadTotal > 0 ? (
            <button type="button" onClick={() => setUnreadOnly(!unreadOnly)} aria-pressed={unreadOnly}
              className={cn("tap inline-flex h-8 shrink-0 items-center gap-1.5 rounded-lg px-2.5 text-body-sm font-medium outline-none transition-colors duration-[var(--dur-1)] focus-visible:shadow-[var(--ring)]", unreadOnly ? "bg-accent text-accent-fg shadow-sm" : "border border-line-2 bg-panel text-fg-2 shadow-xs hover:bg-hover")}>
              {unreadOnly ? "全部" : <><span className="size-1.5 rounded-full bg-accent" aria-hidden />{`未读 ${unreadTotal}`}</>}
            </button>
          ) : null}
        </div>
      </div>
      <div ref={scroller} className="scroll-thin relative min-h-0 flex-1 overflow-y-auto overscroll-contain pt-1" {...pull.bind}>
        {pull.indicator}
        {live.isLoading ? (
          <div className="space-y-1 p-2" aria-busy="true" aria-label="加载中">{[0, 1, 2, 3, 4, 5].map((i) => <div key={i} className="flex gap-2.5 px-2.5 py-2"><Skel className="size-6 rounded-full" /><div className="flex-1 space-y-2 pt-0.5"><div className="flex gap-2"><Skel className="h-3.5 flex-1" /><Skel className="h-3 w-8" /></div><Skel className="h-3 w-2/3" /></div></div>)}</div>
        ) : live.isError ? (
          <Empty title="会话列表加载失败" sub={(live.error as Error).message} action={<Button onClick={() => void live.refetch()}><RefreshCw />重试</Button>} />
        ) : !rows.length ? (
          <Empty icon={<Inbox />} title={q || unreadOnly ? "没有匹配的会话" : mid ? "和这台机器还没有会话" : "还没有会话"}
            sub={q || unreadOnly ? "换个关键词试试" : mid && m?.registered ? "给它发一条消息，回复会像聊天一样流进来" : "左侧选一台机器开始"}
            action={mid && m?.registered && !q && !unreadOnly ? <Button v="primary" onClick={() => nav(`/m/${encodeURIComponent(mid)}/new`)}><SquarePen />新会话</Button> : undefined} />
        ) : (() => {
          const secs = mode === "machine" && !mid
            ? byMachine(rows, order).map((g) => ({ id: "m:" + g.mid, label: <span className="flex min-w-0 items-center gap-1.5"><Avatar id={g.mid} name={names.name(g.mid)} size="xs" /><span className="min-w-0 truncate" title={names.name(g.mid)}>{names.name(g.mid)}</span></span> as ReactNode, rows: g.rows, av: false }))
            : groups.map((g) => ({ id: g.id, label: g.label as ReactNode, rows: g.rows, av: !mid }));
          if (VR && rows.length >= VIRTUAL_MIN) return <VR.VirtualRows scroller={scroller} secs={secs} closed={closed} render={(r, av) => renderRows([r], av)}
            head={(g) => <SectionHead sticky={false} label={g.label} count={g.rows.length} open={!closed.has(g.id)} onToggle={() => toggle(g.id)} />} />;
          return secs.map((g) => (
            <section key={g.id}>
              <SectionHead label={g.label} count={g.rows.length} open={!closed.has(g.id)} onToggle={() => toggle(g.id)} />
              {closed.has(g.id) ? null : renderRows(g.rows, g.av)}
            </section>
          ));
        })()}
        <div className="px-3 py-3">
          <button type="button" onClick={() => setShowClosed(!showClosed)} className="tap rounded-md px-1 text-body-sm text-muted transition-colors duration-[var(--dur-1)] hover:text-fg">
            {showClosed ? "隐藏已关闭 / 已删除" : "显示已关闭 / 已删除的会话"}
          </button>
        </div>
      </div>
      <Dialog open={!!rename} onOpenChange={(v) => { if (!v) setRename(null); }} title="改会话标题" desc="留空恢复自动标题；最多 80 字。">
        <form onSubmit={(e) => { e.preventDefault(); if (rename) void renameThread(qc, rename.thread_id, title.trim()); setRename(null); }} className="space-y-3">
          <Input s="lg" autoFocus value={title} maxLength={80} onChange={(e) => setTitle(e.target.value)} aria-label="会话标题" />
          <div className="flex justify-end gap-2"><Button onClick={() => setRename(null)}>取消</Button><Button type="submit" v="primary">保存</Button></div>
        </form>
      </Dialog>
    </section>
  );
}

export type Sec = { id: string; label: ReactNode; rows: ThreadRow[]; av: boolean };
/** 虚拟滚动实现（含 @tanstack/react-virtual）单独成块：只有行数 ≥ VIRTUAL_MIN 才加载。 */
const virtualModule = lazyModule(() => import("./VirtualRows"));
