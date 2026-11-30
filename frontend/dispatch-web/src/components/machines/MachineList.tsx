import { useMemo, useRef, useState, type PointerEvent as RPE, type ReactNode } from "react";
import { Link, useLocation, useNavigate, useParams } from "react-router";
import { useQueryClient } from "@tanstack/react-query";
import { BellOff, Bell, ChevronDown, ChevronRight, GripVertical, Info, KeyRound, LayoutDashboard, MessagesSquare, MoreHorizontal, Pencil, Pin, PinOff, SquarePen, Trash2, Undo2 } from "lucide-react";
import type { Machine } from "@/lib/types";
import { mState, osName, protoLabel } from "@/lib/machine";
import { cn } from "@/lib/util";
import { unreadCount, pickThread } from "@/lib/sessions";
import { prefetchThread, useMachines, useNames, useThreads } from "@/data/queries";
import { useLiveCtx } from "@/data/liveUnread";
import { muteMachine, orderMachines, pinMachine, pinnedFirst, removeMachine, restoreMachine } from "@/data/actions";
import { useUI } from "@/store/ui";
import { Avatar, Empty, Skel } from "@/components/ui/misc";
import { Segmented } from "@/components/ui/segmented";
import { SearchField } from "@/components/ui/input";
import { Button } from "@/components/ui/button";
import { Menu, RowContextMenu, type MenuItem } from "@/components/ui/menu";
import { AliasDialog, TokenDialog } from "./dialogs";
import { HarkLine } from "./HarkAccount";

export function useCurrentMachine(): string | undefined {
  const { mid, tid } = useParams();
  const rows = useThreads();
  if (mid) return mid;
  if (tid) return rows.data?.find((r) => r.thread_id === tid || r.latest_turn_id === tid)?.machine_id;
  return undefined;
}

export function MachineList({ compact, onPick }: { compact?: boolean; onPick?: () => void }) {
  const nav = useNavigate();
  const qc = useQueryClient();
  const q = useMachines();
  const names = useNames();
  const rows = useThreads();
  const seen = useUI((s) => s.seen);
  const lu = useLiveCtx();
  const cur = useCurrentMachine();
  const [mq, setMq] = useState("");
  const [scope, setScope] = useState<"avail" | "all">(() => { try { return (localStorage.getItem("dispatch-mscope") as "avail" | "all") || "avail"; } catch { return "avail"; } });
  const [alias, setAlias] = useState<Machine | null>(null);
  const [token, setToken] = useState<Machine | null>(null);
  const [showRemoved, setShowRemoved] = useState(false);
  const [drag, setDrag] = useState<{ id: string; over: number } | null>(null);
  const listRef = useRef<HTMLDivElement>(null);
  const ms = q.data?.machines ?? [];
  const removed = q.data?.removed ?? [];
  const avail = (m: Machine) => m.registered;
  const shown = useMemo(() => ms.filter((m) => (scope === "all" || avail(m)) && (!mq || [m.id, m.display_name, m.alias ?? ""].join(" ").toLowerCase().includes(mq.toLowerCase()))), [ms, scope, mq]);
  const busy = (m: Machine) => (m.current?.running ?? 0) + (m.current?.queued ?? 0);
  const setSc = (s: "avail" | "all") => { setScope(s); try { localStorage.setItem("dispatch-mscope", s); } catch { /* ignore */ } };

  // 拖拽排序：按住把手上下拖；松手后把新顺序写到服务端（/machines/order）
  const onDown = (e: RPE, id: string) => {
    if (e.button !== 0) return;
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    setDrag({ id, over: shown.findIndex((m) => m.id === id) });
  };
  const onMove = (e: RPE) => {
    if (!drag || !listRef.current) return;
    const els = [...listRef.current.querySelectorAll<HTMLElement>("[data-mrow]")];
    let over = els.length - 1;
    for (let i = 0; i < els.length; i++) { const r = (els[i] as HTMLElement).getBoundingClientRect(); if (e.clientY < r.top + r.height / 2) { over = i; break; } }
    if (over !== drag.over) setDrag({ ...drag, over });
  };
  const onUp = () => {
    if (!drag) return;
    const ids = shown.map((m) => m.id).filter((i) => i !== drag.id);
    ids.splice(drag.over, 0, drag.id);
    setDrag(null);
    if (ids.join() !== shown.map((m) => m.id).join()) void orderMachines(qc, pinnedFirst([...ids, ...ms.map((m) => m.id).filter((i) => !ids.includes(i))], ms));
  };
  // Alt+↑/↓：在同一组（置顶 / 非置顶）里和相邻那台交换；置顶的永远排在前面（服务端也这样排）
  const move = (id: string, d: number) => {
    const ids = shown.map((m) => m.id);
    const i = ids.indexOf(id), j = i + d;
    const a = shown[i], b = shown[j];
    if (!a || !b || !!a.pinned !== !!b.pinned) return;
    [ids[i], ids[j]] = [ids[j] as string, ids[i] as string];
    void orderMachines(qc, [...ids, ...ms.map((m) => m.id).filter((x) => !ids.includes(x))]);
  };
  const ordered = drag ? (() => { const a = shown.filter((m) => m.id !== drag.id); a.splice(drag.over, 0, shown.find((m) => m.id === drag.id) as Machine); return a; })() : shown;

  const nAvail = ms.filter(avail).length;
  return (
    <div className="flex min-h-0 flex-1 flex-col">
      <nav className="space-y-px px-2 pt-2" aria-label="视图">
        <NavItem to="/" icon={<LayoutDashboard />} label="总览" compact={compact} onPick={onPick} end />
        <NavItem to="/all" icon={<MessagesSquare />} label="全部会话" compact={compact} onPick={onPick} badge={unreadCount(rows.data ?? [], seen, undefined, lu)} />
      </nav>
      {!compact ? (
        <div className="space-y-2 px-3 pt-4 pb-1.5">
          <div className="flex items-center gap-2"><span className="flex-1 text-caption font-medium text-faint">机器</span>
            <Segmented size="xs" label="机器范围" value={scope} onChange={setSc} items={[{ value: "avail", label: `可派发 ${nAvail}` }, { value: "all", label: `全部 ${ms.length}` }]} />
          </div>
          <SearchField s="sm" value={mq} onChange={(e) => setMq(e.target.value)} placeholder="搜机器名 / 别名 / IP" aria-label="搜机器" />
        </div>
      ) : <div className="mx-3 my-2 h-px bg-line" />}
      <div ref={listRef} className="scroll-thin min-h-0 flex-1 space-y-px overflow-y-auto px-2 pb-2" onPointerMove={onMove} onPointerUp={onUp} onPointerCancel={() => setDrag(null)} aria-label="机器列表">
        {q.isLoading ? [0, 1, 2].map((i) => <div key={i} className="flex items-center gap-2.5 px-2 py-2"><Skel className="size-8 rounded-full" />{compact ? null : <div className="flex-1 space-y-1.5"><Skel className="h-3 w-2/3" /><Skel className="h-2.5 w-1/2" /></div>}</div>)
          : q.isError ? <Empty title="机器列表加载失败" sub={(q.error as Error).message} action={<Button s="sm" onClick={() => void q.refetch()}>重试</Button>} />
          : !ordered.length ? <div className="px-2 py-6 text-center text-body text-muted">{mq ? "没有匹配的机器" : "还没有机器接入"}</div>
          : ordered.map((m) => {
            const st = mState(m, names.fetchedAt);
            const nm = names.name(m.id);
            const unread = unreadCount(rows.data ?? [], seen, m.id, lu);
            const sel = cur === m.id;
            const best = pickThread(rows.data ?? [], m.id);
            const targetHref = best ? `/t/${encodeURIComponent(best.thread_id)}` : `/m/${encodeURIComponent(m.id)}`;
            const menuItems: (MenuItem | "sep")[] = [
              { label: "新会话", icon: <SquarePen />, onSelect: () => nav(`/m/${encodeURIComponent(m.id)}/new`), hidden: !m.registered, kbd: "N" },
              { label: "机器详情", icon: <Info />, onSelect: () => nav(`/m/${encodeURIComponent(m.id)}/info`) },
              { label: m.alias ? "改别名" : "设置别名", icon: <Pencil />, onSelect: () => setAlias(m) },
              { label: m.pinned ? "取消置顶" : "置顶", icon: m.pinned ? <PinOff /> : <Pin />, onSelect: () => void pinMachine(qc, m.id, !m.pinned) },
              { label: m.muted ? "取消静音" : "静音（不弹通知）", icon: m.muted ? <Bell /> : <BellOff />, onSelect: () => void muteMachine(qc, m.id, !m.muted) },
              { label: m.registered ? "重置令牌" : "生成令牌", icon: <KeyRound />, onSelect: () => setToken(m) },
              "sep",
              { label: "移除机器", icon: <Trash2 />, danger: true, onSelect: () => void removeMachine(qc, m.id, nm, busy(m)), hidden: !m.registered },
            ];
            return (
              <RowContextMenu key={m.id} items={menuItems}>
              <div data-mrow={m.id} className={cn("group relative rounded-lg", drag?.id === m.id && "bg-panel opacity-80 shadow-pop ring-1 ring-accent")}>
                <Link to={targetHref} onClick={onPick} aria-current={sel ? "page" : undefined} title={`${nm}${m.alias ? `（${m.display_name}）` : ""} · ${st.label}`}
                  onMouseEnter={() => { if (best) prefetchThread(qc, best.thread_id, m.id); }}
                  onTouchStart={() => { if (best) prefetchThread(qc, best.thread_id, m.id); }}
                  onKeyDown={(e) => { if (e.altKey && (e.key === "ArrowUp" || e.key === "ArrowDown")) { e.preventDefault(); move(m.id, e.key === "ArrowUp" ? -1 : 1); } }}
                  className={cn("tap flex items-center gap-2.5 rounded-lg px-2 py-1.5 outline-none transition-colors duration-[var(--dur-1)] hover:bg-hover focus-visible:shadow-[var(--ring)]", sel && "bg-active hover:bg-active", !avail(m) && "opacity-60", compact && "justify-center px-0")}>
                  <Avatar id={m.id} name={nm} st={st.dot} />
                  {compact ? null : (
                    <span className="min-w-0 flex-1">
                      <span className="flex items-center gap-1">
                        <span className={cn("truncate text-body font-medium", sel ? "text-fg" : "text-fg-2")}>{nm}</span>
                        {m.pinned ? <Pin className="size-3 shrink-0 text-accent-ink" aria-label="已置顶" /> : null}
                        {m.muted ? <BellOff className="size-3 shrink-0 text-faint" aria-label="已静音" /> : null}
                      </span>
                      {m.registered ? <HarkLine m={m} compact /> : null}
                      <span className="flex items-center gap-1 truncate text-body-sm text-muted">
                        <span className="truncate">{m.alias ? m.display_name + " · " : ""}{st.short}{m.current?.running ? ` · 工作中 ${m.current.running}` : ""}{m.current?.queued ? ` · 发送中 ${m.current.queued}` : ""}</span>
                      </span>
                    </span>
                  )}
                  {unread && !compact ? <span className="tnum min-w-[18px] rounded-full bg-accent px-1.5 text-center text-caption leading-[18px] font-semibold text-accent-fg group-hover:invisible group-focus-within:invisible" aria-label={`${unread} 个未读会话`}>{unread}</span> : null}
                  {unread && compact ? <span className="absolute top-1 right-2 size-2 rounded-full bg-accent ring-2 ring-panel-2" aria-label={`${unread} 个未读会话`} /> : null}
                </Link>
                {compact ? null : (
                  <div className="absolute top-1/2 right-1 hidden -translate-y-1/2 items-center gap-0.5 group-focus-within:flex group-hover:flex">
                    <button type="button" aria-label={`拖动排序 ${nm}（也可 Alt+↑/↓）`} onPointerDown={(e) => onDown(e, m.id)} className="tap inline-flex size-6 cursor-grab touch-none items-center justify-center rounded-md text-faint hover:bg-active hover:text-fg active:cursor-grabbing"><GripVertical className="size-3.5" /></button>
                    <Menu trigger={<Button v="subtle" s="iconSm" aria-label={`${nm} 的操作`}><MoreHorizontal /></Button>} items={menuItems} />
                  </div>
                )}
                <span className="sr-only">{protoLabel(m)}{osName(m.os) ? " · " + osName(m.os) : ""}</span>
              </div>
              </RowContextMenu>
            );
          })}
        {!compact && removed.length ? (
          <div className="mt-3">
            <button type="button" onClick={() => setShowRemoved(!showRemoved)} className="tap flex items-center gap-1 rounded-md px-2 py-1 text-caption font-medium text-faint hover:text-fg" aria-expanded={showRemoved}>
              {showRemoved ? <ChevronDown className="size-3.5" /> : <ChevronRight className="size-3.5" />}已移除 {removed.length}
            </button>
            {showRemoved ? removed.map((m) => (
              <div key={m.id} className="flex items-center gap-2 px-2 py-1.5 text-body text-muted">
                <Avatar id={m.id} name={names.name(m.id)} size="sm" /><span className="min-w-0 flex-1 truncate">{names.name(m.id)}</span>
                <Button s="sm" v="ghost" onClick={() => void restoreMachine(qc, m.id)}><Undo2 />恢复</Button>
              </div>
            )) : null}
          </div>
        ) : null}
      </div>
      <AliasDialog m={alias} onClose={() => setAlias(null)} />
      <TokenDialog m={token} onClose={() => setToken(null)} />
    </div>
  );
}

function NavItem({ to, icon, label, compact, badge, onPick, end }: { to: string; icon: ReactNode; label: string; compact?: boolean; badge?: number; onPick?: () => void; end?: boolean }) {
  const { pathname } = useLocation();
  const on = end ? pathname === to : pathname.startsWith(to);
  return (
    <Link to={to} onClick={onPick} aria-current={on ? "page" : undefined} title={label}
      className={cn("tap relative flex h-8 items-center gap-2.5 rounded-lg px-2 text-body text-fg-2 outline-none transition-colors duration-[var(--dur-1)] hover:bg-hover hover:text-fg focus-visible:shadow-[var(--ring)] [&_svg]:size-4 [&_svg]:text-muted", on && "bg-active font-medium text-fg hover:bg-active [&_svg]:text-fg", compact && "justify-center px-0")}>
      {icon}{compact ? null : <span className="flex-1">{label}</span>}
      {badge && !compact ? <span className="tnum rounded-full bg-accent-soft px-1.5 text-caption leading-[18px] font-semibold text-accent-ink">{badge}</span> : null}
      {badge && compact ? <span className="absolute top-1 right-2 size-2 rounded-full bg-accent ring-2 ring-panel-2" aria-hidden /> : null}
    </Link>
  );
}
