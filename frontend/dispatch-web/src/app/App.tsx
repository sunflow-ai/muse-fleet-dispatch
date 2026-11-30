import { lazy, Suspense, useEffect, useMemo, useRef, useState, type KeyboardEvent as RKeyboardEvent, type PointerEvent as RPointerEvent, type ReactNode } from "react";
import { createHashRouter, Navigate, Outlet, RouterProvider, useLocation, useMatch, useNavigate, useParams, useRouteError } from "react-router";
import { QueryClientProvider, useQueryClient, type QueryClient } from "@tanstack/react-query";
import * as Tip from "@radix-ui/react-tooltip";
import { toast, loadSonner } from "@/lib/toast";
import { ArrowLeft, Bell, BellOff, ChevronRight, ChevronsLeft, ChevronsRight, History, Keyboard, LayoutDashboard, Maximize, MessagesSquare, Minimize, MoreHorizontal, Moon, PanelLeft, PanelLeftOpen, Search, Server, Settings2, Sun, SunMoon, SquarePen } from "lucide-react";
import { qk, useMachines, useNames, useThreads } from "@/data/queries";
import type { ThreadRow } from "@/lib/types";
import { connectLive } from "@/data/realtime";
import { migrateLocalAliases } from "@/data/actions";
import { awaitingCount, isUnread, pickThread, unreadCount } from "@/lib/sessions";
import { useLiveCtx, useLivePoll, useMarkLiveSeen, usePassthroughIds } from "@/data/liveUnread";
import { useLive } from "@/store/live";
import { askPermission, setUnreadBadges } from "@/lib/notify";
import { useUI } from "@/store/ui";
import { cn, isMac, typingIn } from "@/lib/util";
import { MachineList, useCurrentMachine } from "@/components/machines/MachineList";
import { SessionList } from "@/components/sessions/SessionList";
import { Overview } from "@/components/overview/Overview";
import { ConfirmHost } from "@/components/ui/confirm";
import { Button, IconBtn, buttonCls } from "@/components/ui/button";
import { Menu, menuModule } from "@/components/ui/menu";
import { Avatar, cardCls, Empty, Kbd } from "@/components/ui/misc";
import { Drawer, dialogModule } from "@/components/ui/dialog";
import { Tooltip } from "@/components/ui/tooltip";
import { ConnBadge } from "./ConnBadge";
import { ManualCopy } from "./ManualCopy";
import { useHotkeys, useMedia, useViewportHeight } from "./hooks";
import { useVersionCheck } from "./version";
import { ThreadSkeleton } from "./ThreadSkeleton";

const Palette = lazy(() => import("./Palette"));
const Help = lazy(() => import("./Help"));
const Preview = lazy(() => import("@/components/preview/Preview"));
// 会话页（Markdown、卡片、决策、附件）与机器详情单独成块：总览首屏不需要它们
const ThreadView = lazy(() => import("@/components/thread/ThreadView").then((m) => ({ default: m.ThreadView })));
const NewSession = lazy(() => import("@/components/thread/NewSession").then((m) => ({ default: m.NewSession })));
const MachineDetail = lazy(() => import("@/components/machines/MachineDetail").then((m) => ({ default: m.MachineDetail })));
// sonner 的 <Toaster> 单独成块：首屏不下载，空闲时（或第一次弹 toast 时）再加载
const Toaster = lazy(() => loadSonner().then((m) => ({ default: m.Toaster })));
const Loading = () => <ThreadSkeleton />;

const TOAST_THEME = { system: "主题：跟随系统", light: "主题：浅色", dark: "主题：深色" } as const;
const cycleTheme = () => { const n = useUI.getState().cycleTheme(); toast.message(TOAST_THEME[n]); };

function useNotifyToggle() {
  const notify = useUI((s) => s.notify);
  const setNotify = useUI((s) => s.setNotify);
  const toggle = async () => {
    if (notify) { setNotify(false); toast.message("已关闭浏览器通知"); return; }
    const p = await askPermission();
    if (p === "granted") { setNotify(true); toast.success("已开启：页面不在前台时，待决策/失败/完成会弹通知"); }
    else toast.error(p === "unsupported" ? "这个浏览器不支持通知" : "浏览器拒绝了通知权限，请在地址栏左侧的站点设置里允许");
  };
  return { notify, toggle };
}

/** 设置菜单（主题 / 通知 / 布局 / 帮助 / 旧版）：侧栏底部与手机顶栏共用同一组操作。 */
function SettingsMenu({ trigger, layout }: { trigger: ReactNode; layout?: boolean }) {
  const { notify, toggle } = useNotifyToggle();
  const L = useUI.getState;
  return (
    <Menu trigger={trigger} align="start" items={[
      { label: notify ? "关闭浏览器通知" : "开启浏览器通知", icon: notify ? <BellOff /> : <Bell />, onSelect: () => void toggle() },
      { label: "切换主题", icon: <SunMoon />, onSelect: cycleTheme, kbd: "T" },
      { label: "快捷键与接入协议", icon: <Keyboard />, onSelect: () => L().setHelp(true), kbd: "?" },
      ...(layout ? ["sep" as const,
        { label: "默认布局", icon: <PanelLeft />, onSelect: () => L().applyPreset("default") },
        { label: "宽左栏（盯机器）", icon: <PanelLeft />, onSelect: () => L().applyPreset("wideNav") },
        { label: "宽右栏（盯队列）", icon: <PanelLeft />, onSelect: () => L().applyPreset("wideSessions") },
        { label: "专注模式", icon: <Maximize />, onSelect: () => L().applyPreset("focus"), kbd: "Esc" },
      ] : []),
      "sep",
      { label: "打开旧版界面（ui3）", icon: <History />, onSelect: () => location.assign(location.pathname + "?ui=classic") },
    ]} />
  );
}

/** 手机顶栏右侧：搜索 + 设置（与旧版 TopActions compact 等价）。 */
function TopActions({ compact }: { compact?: boolean }) {
  const theme = useUI((s) => s.theme);
  return (
    <div className="flex items-center gap-0.5">
      <IconBtn s="iconSm" label="搜索 / 跳转" kbd="⌘K" onClick={() => useUI.getState().setPalette(true)}><Search /></IconBtn>
      {compact ? null : <IconBtn s="iconSm" label="切换主题" kbd="T" onClick={cycleTheme}>{theme === "dark" ? <Moon /> : theme === "light" ? <Sun /> : <SunMoon />}</IconBtn>}
      <SettingsMenu trigger={<Button v="ghost" s="iconSm" aria-label="设置"><MoreHorizontal /></Button>} />
    </div>
  );
}

/** 品牌标：渐变方块 + 「调」，侧栏与手机抽屉共用。 */
function Logo({ className }: { className?: string }) {
  return <span aria-hidden className={cn("inline-flex size-6 shrink-0 items-center justify-center rounded-md bg-[linear-gradient(140deg,var(--accent),color-mix(in_srgb,var(--accent)_60%,#c026d3))] text-body-sm font-bold text-white shadow-[inset_0_0_0_1px_rgb(255_255_255/0.18)]", className)}>调</span>;
}

function Brand() {
  const toggleNav = useUI((s) => s.toggleNav);
  return (
    <div className="flex h-12 shrink-0 items-center gap-2 pr-2 pl-3">
      <Logo />
      <div className="min-w-0 flex-1"><div className="truncate text-body-lg leading-4 font-semibold tracking-tight">调度</div><div className="truncate text-caption leading-4 text-faint">浏览器自动化 · 流式对话</div></div>
      <ConnBadge />
      <IconBtn s="iconSm" label="收起导航栏" kbd="⌘B" onClick={toggleNav}><PanelLeft /></IconBtn>
    </div>
  );
}

/** 侧栏里的「假输入框」：点开 ⌘K 命令面板（Linear / Vercel 同款入口）。 */
function SearchTrigger({ compact }: { compact?: boolean }) {
  const open = () => useUI.getState().setPalette(true);
  if (compact) return <IconBtn label="搜索 / 跳转" kbd="⌘K" onClick={open}><Search /></IconBtn>;
  return (
    <button type="button" onClick={open} aria-label="搜索 / 跳转（⌘K）"
      className="tap flex h-8 w-full items-center gap-2 rounded-lg border border-line-2 bg-panel px-2.5 text-body text-faint shadow-xs outline-none transition-[border-color,color] duration-[var(--dur-1)] hover:border-line-strong hover:text-muted focus-visible:shadow-[var(--ring)]">
      <Search className="size-3.5" /><span className="flex-1 text-left">搜索或跳转…</span><Kbd className="h-[18px] border-b">{isMac() ? "⌘" : "Ctrl"} K</Kbd>
    </button>
  );
}

/** 侧栏底部：回工作台 + 主题 + 设置。 */
function SideFooter({ compact }: { compact?: boolean }) {
  const theme = useUI((s) => s.theme);
  return (
    <div className={cn("flex shrink-0 items-center gap-0.5 border-t border-line p-2", compact && "flex-col")}>
      <Tooltip content="回工作台"><a href="../" aria-label="回工作台" className={cn(buttonCls({ v: "ghost", s: "iconSm" }))}><ArrowLeft /></a></Tooltip>
      {compact ? null : <span className="flex-1" />}
      <IconBtn s="iconSm" label="切换主题" kbd="T" onClick={cycleTheme}>{theme === "dark" ? <Moon /> : theme === "light" ? <Sun /> : <SunMoon />}</IconBtn>
      <IconBtn s="iconSm" label="快捷键与接入协议" kbd="?" onClick={() => useUI.getState().setHelp(true)}><Keyboard /></IconBtn>
      <SettingsMenu layout trigger={<Button v="ghost" s="iconSm" aria-label="设置"><Settings2 /></Button>} />
    </div>
  );
}

/** 切机器聊天跟随（ui3 行为）：点左侧机器，右侧立即打开它最该看的会话；没有会话就是新会话页。 */
function MachineFollow() {
  const { mid = "" } = useParams();
  const rows = useThreads();
  const names = useNames();
  if (!rows.data) return <ThreadSkeleton />;
  const best = pickThread(rows.data, mid);
  if (best) return <Navigate to={`/t/${encodeURIComponent(best.thread_id)}`} replace />;
  if (names.get(mid)) return <Navigate to={`/m/${encodeURIComponent(mid)}/new`} replace />;
  return <Empty className="h-full" icon={<Server />} title="机器不存在" sub={`列表里找不到「${mid}」`} />;
}

function NewPick() {
  const cur = useCurrentMachine();
  const names = useNames();
  const nav = useNavigate();
  const reg = names.list.filter((m) => m.registered && !m.removed_at);
  if (cur) return <Navigate to={`/m/${encodeURIComponent(cur)}/new`} replace />;
  return (
    <div className="mx-auto max-w-md p-6 md:p-10">
      <h1 className="text-headline font-semibold">新会话</h1>
      <p className="mt-1 mb-4 text-body text-muted">选一台机器开始对话。</p>
      <ul className={cn(cardCls(), "divide-y divide-line overflow-hidden")}>
        {reg.map((m) => <li key={m.id}><button type="button" onClick={() => nav(`/m/${encodeURIComponent(m.id)}/new`)} className="tap flex w-full items-center gap-3 px-3 py-2.5 text-left text-body transition-colors duration-[var(--dur-1)] hover:bg-hover"><Avatar id={m.id} name={names.name(m.id)} size="sm" /><span className="min-w-0 flex-1 truncate font-medium" title={names.name(m.id)}>{names.name(m.id)}</span><ChevronRight className="size-4 text-faint" /></button></li>)}
      </ul>
    </div>
  );
}

function MobileTop({ title, back }: { title: string; back?: string }) {
  const nav = useNavigate();
  return (
    <div className="safe-t flex h-12 shrink-0 items-center gap-1 border-b border-line bg-panel/90 px-1.5 backdrop-blur-xl">
      {back ? <IconBtn label="返回" onClick={() => nav(back)}><ArrowLeft /></IconBtn> : <span className="pl-2"><Logo /></span>}
      <h1 className="min-w-0 flex-1 truncate px-1.5 text-title font-semibold tracking-tight">{title}</h1>
      <ConnBadge compact /><TopActions compact />
    </div>
  );
}

/** 手机底部导航（iOS Tab Bar 规范：49pt + 安全区，图标 + 文字，当前项强调色）。机器在抽屉里。 */
function MobileTabs({ onMachines }: { onMachines: () => void }) {
  const { pathname } = useLocation();
  const nav = useNavigate();
  const rows = useThreads();
  const seen = useUI((s) => s.seen);
  const lu = useLiveCtx();
  const unread = unreadCount(rows.data ?? [], seen, undefined, lu);
  const tab = (on: boolean) => cn("tap relative flex flex-1 flex-col items-center justify-center gap-0.5 pt-1.5 pb-1 text-caption font-medium outline-none transition-colors duration-[var(--dur-1)] [&_svg]:size-[22px] focus-visible:text-accent-ink", on ? "text-accent-ink" : "text-muted");
  return (
    <nav aria-label="底部导航" className="safe-b shrink-0 border-t border-line bg-panel/90 backdrop-blur-xl">
      <div className="flex h-[52px]">
        <button type="button" className={tab(pathname === "/")} aria-current={pathname === "/" ? "page" : undefined} onClick={() => nav("/")}><LayoutDashboard />总览</button>
        <button type="button" className={tab(pathname === "/all")} aria-current={pathname === "/all" ? "page" : undefined} onClick={() => nav("/all")}>
          <MessagesSquare />会话{unread ? <span className="tnum absolute top-1 left-[calc(50%+6px)] min-w-4 rounded-full bg-accent px-1 text-[10px] leading-4 text-accent-fg" aria-label={`${unread} 个未读`}>{unread}</span> : null}
        </button>
        <button type="button" className={tab(pathname.startsWith("/m/"))} onClick={onMachines}><Server />机器</button>
        <button type="button" className={tab(false)} onClick={() => useUI.getState().setPalette(true)}><Search />搜索</button>
      </div>
    </nav>
  );
}

/** 栏间分隔线：拖动调宽、双击复位、方向键微调；悬停时顶部小按钮收起相邻栏。 */
function PaneResizer({ value, min, max, dflt, onChange, label, dir, onCollapse, collapseLabel }: {
  value: number; min: number; max: number; dflt: number;
  onChange: (w: number) => void; label: string; dir: "left" | "right";
  onCollapse: () => void; collapseLabel: string;
}) {
  const drag = useRef<{ x: number; w: number; last: number } | null>(null);
  const down = (e: RPointerEvent<HTMLDivElement>) => {
    e.preventDefault();
    drag.current = { x: e.clientX, w: value, last: value };
    document.documentElement.style.cursor = "col-resize";
    const move = (ev: PointerEvent) => { const d = drag.current; if (d) { d.last = d.w + ev.clientX - d.x; onChange(d.last); } };
    const up = () => { const d = drag.current; drag.current = null; document.documentElement.style.cursor = ""; window.removeEventListener("pointermove", move); window.removeEventListener("pointerup", up); if (d && Math.abs(d.last - dflt) <= 8) onChange(dflt); };
    window.addEventListener("pointermove", move);
    window.addEventListener("pointerup", up);
  };
  const key = (e: RKeyboardEvent<HTMLDivElement>) => {
    const step = e.shiftKey ? 32 : 8;
    if (e.key === "ArrowLeft") { e.preventDefault(); onChange(value - step); }
    else if (e.key === "ArrowRight") { e.preventDefault(); onChange(value + step); }
  };
  return (
    <div role="separator" aria-orientation="vertical" aria-label={`${label}宽度`} aria-valuenow={value} aria-valuemin={min} aria-valuemax={max}
      tabIndex={0} title={`${label} ${value}px（拖动调宽，双击复位）`}
      onPointerDown={down} onDoubleClick={() => onChange(dflt)} onKeyDown={key}
      className="group relative z-10 -mx-1.5 w-3 shrink-0 cursor-col-resize touch-none outline-none">
      <div className="absolute inset-y-0 left-1/2 w-px -translate-x-1/2 bg-line transition-[background-color,width] duration-[var(--dur-1)] group-hover:w-[3px] group-hover:bg-accent/60 group-focus-visible:w-[3px] group-focus-visible:bg-accent group-active:bg-accent" />
      <button type="button" aria-label={collapseLabel} title={collapseLabel} onClick={onCollapse}
        className="absolute top-3 left-1/2 hidden size-5 -translate-x-1/2 items-center justify-center rounded-md border border-line-2 bg-panel text-muted opacity-0 shadow-sm hover:text-fg group-hover:flex group-hover:opacity-100 group-focus-visible:flex group-focus-visible:opacity-100">
        {dir === "left" ? <ChevronsLeft className="size-3" /> : <ChevronsRight className="size-3" />}
      </button>
    </div>
  );
}

function Shell() {
  const mobile = useMedia("(max-width: 767px)");
  const mSub = useMatch("/m/:mid/:sub");
  const mTop = useMatch("/m/:mid");
  const mid = mSub?.params.mid ?? mTop?.params.mid;
  const tMatch = useMatch("/t/:tid");
  const isThread = !!tMatch;
  const isNew = mSub?.params.sub === "new";
  const isHome = !!useMatch("/");
  const isAll = !!useMatch("/all");
  const machineOfThread = useCurrentMachine();
  const names = useNames();
  const preview = useUI((s) => s.preview);
  const pane = mid ?? (isThread ? machineOfThread : undefined);
  const [drawer, setDrawer] = useState(false);
  useViewportHeight();
  const wide = useMedia("(min-width: 1024px)");
  const navW = useUI((s) => s.navW);
  const sessionsW = useUI((s) => s.sessionsW);
  const navCollapsed = useUI((s) => s.navCollapsed);
  const sessionsCollapsed = useUI((s) => s.sessionsCollapsed);
  const focus = useUI((s) => s.focus);
  const setNavW = useUI((s) => s.setNavW);
  const setSessionsW = useUI((s) => s.setSessionsW);
  const toggleNav = useUI((s) => s.toggleNav);
  const toggleSessions = useUI((s) => s.toggleSessions);
  const toggleFocus = useUI((s) => s.toggleFocus);
  // 中间会话列表自动隐藏：进入某个会话或新会话页就收起（只留左侧展开细条），
  // 把宽度让给聊天区；用户可随时点细条/⌘⇧B 展开，切换到下一个会话时会再次自动收起。
  useEffect(() => {
    if ((isThread || isNew) && !useUI.getState().sessionsCollapsed) useUI.getState().toggleSessions();
  }, [isThread, isNew, tMatch?.params.tid, mid]);
  // 点「全部会话」：中间列表自动展开（否则只看到总览，和导航名不符）
  useEffect(() => {
    if (isAll && useUI.getState().sessionsCollapsed) useUI.getState().toggleSessions();
  }, [isAll]);
  // ⌘/Ctrl+B 收起导航栏、⌘/Ctrl+Shift+B 收起会话列表、Esc 退出专注（输入框里不触发）。
  useEffect(() => {
    const on = (e: KeyboardEvent) => {
      if (typingIn(e.target)) return;
      const mod = e.metaKey || e.ctrlKey;
      if (mod && e.key.toLowerCase() === "b") {
        e.preventDefault();
        if (e.shiftKey) useUI.getState().toggleSessions();
        else useUI.getState().toggleNav();
        return;
      }
      if (e.key === "Escape" && useUI.getState().focus && !document.querySelector("[role=dialog][data-state=open]")) useUI.getState().toggleFocus();
    };
    window.addEventListener("keydown", on);
    return () => window.removeEventListener("keydown", on);
  }, []);
  if (mobile) {
    // 手机：单栏层级导航（总览/机器 → 会话列表 → 会话）+ 顶层页底部导航 + 机器抽屉
    let body;
    const top = isHome || isAll || (!!mTop && !!mid);
    if (isHome) body = <><MobileTop title="调度" /><div className="min-h-0 flex-1 overflow-y-auto overscroll-contain"><Overview /><div className="border-t border-line bg-panel"><MachineList /></div></div></>;
    else if (isAll) body = <><MobileTop title="全部会话" back="/" /><div className="min-h-0 flex-1"><SessionList /></div></>;
    else if (mTop && mid) body = <><MobileTop title={names.name(mid)} back="/" /><div className="min-h-0 flex-1"><SessionList mid={mid} /></div><MobileFab mid={mid} /></>;
    else body = <div className="safe-t flex min-h-0 flex-1 flex-col"><Outlet /></div>;
    return (
      <div className="flex flex-col bg-panel" style={{ height: "var(--app-h, 100dvh)" }}>
        {body}
        {top ? <MobileTabs onMachines={() => setDrawer(true)} /> : null}
        <Drawer open={drawer} onOpenChange={setDrawer} title="机器">
          <div className="flex h-12 shrink-0 items-center gap-2 border-b border-line px-3"><Logo /><span className="flex-1 text-title font-semibold">机器</span><ConnBadge compact /></div>
          <MachineList onPick={() => setDrawer(false)} />
        </Drawer>
        <Suspense>{preview ? <Preview mobile /> : null}</Suspense>
      </div>
    );
  }
  return (
    <div className="flex h-dvh-safe overflow-hidden bg-bg">
      {focus ? null : (
        <aside style={wide ? { width: navCollapsed ? 60 : navW } : undefined} className="flex w-[60px] shrink-0 flex-col border-r border-line bg-panel-2 lg:w-60" aria-label="导航">
          <div className={navCollapsed ? "hidden" : "hidden lg:block"}><Brand /></div>
          <div className={cn("flex h-12 shrink-0 items-center justify-center", navCollapsed ? "" : "lg:hidden")}>
            {navCollapsed ? <IconBtn label="展开导航栏" kbd="⌘B" onClick={toggleNav}><PanelLeft /></IconBtn> : <Logo className="size-7" />}
          </div>
          <div className={cn("flex justify-center pb-1", navCollapsed ? "" : "lg:hidden")}><ConnBadge compact /></div>
          <div className={navCollapsed ? "hidden" : "hidden px-2 pt-0.5 pb-1 lg:block"}><SearchTrigger /></div>
          <div className={cn("flex justify-center", navCollapsed ? "" : "lg:hidden")}><SearchTrigger compact /></div>
          <div className={cn("flex min-h-0 flex-1 flex-col", navCollapsed ? "" : "lg:hidden")}><MachineList compact /></div>
          <div className={cn("hidden min-h-0 flex-1 flex-col", navCollapsed ? "" : "lg:flex")}><MachineList /></div>
          <div className={navCollapsed ? "hidden" : "hidden lg:block"}><SideFooter /></div>
          <div className={navCollapsed ? "" : "lg:hidden"}><SideFooter compact /></div>
        </aside>
      )}
      {focus || !wide || navCollapsed ? null : (
        <PaneResizer value={navW} min={240} max={420} dflt={240} onChange={setNavW} label="导航栏" dir="left" onCollapse={toggleNav} collapseLabel="收起导航栏" />
      )}
      {focus ? null : sessionsCollapsed ? (
        <div className="flex w-11 shrink-0 flex-col items-center gap-1 border-r border-line bg-panel pt-2.5">
          <IconBtn s="iconSm" label="展开会话列表" kbd="⌘⇧B" onClick={toggleSessions}><PanelLeftOpen /></IconBtn>
        </div>
      ) : (
        <div style={wide ? { width: sessionsW } : undefined} className="w-[300px] shrink-0 border-r border-line xl:w-[320px]"><SessionList mid={pane} /></div>
      )}
      {focus || !wide || sessionsCollapsed ? null : (
        <PaneResizer value={sessionsW} min={240} max={520} dflt={300} onChange={setSessionsW} label="会话列表" dir="right" onCollapse={toggleSessions} collapseLabel="收起会话列表" />
      )}
      <main className={cn("min-w-0 flex-1 bg-bg", focus && "mx-auto w-full max-w-[860px]")}><Outlet /></main>
      {focus ? (
        <div className="fixed top-2 right-2 z-30 rounded-lg border border-line bg-panel shadow-pop">
          <IconBtn label="退出专注模式" kbd="Esc" onClick={toggleFocus}><Minimize /></IconBtn>
        </div>
      ) : null}
      <Suspense>{preview ? <Preview mobile={false} /> : null}</Suspense>
    </div>
  );
}
function MobileFab({ mid }: { mid: string }) {
  const nav = useNavigate();
  const names = useNames();
  if (!names.get(mid)?.registered) return null;
  return (
    <button type="button" onClick={() => nav(`/m/${encodeURIComponent(mid)}/new`)} aria-label="新会话"
      className="fixed right-4 bottom-[calc(env(safe-area-inset-bottom)+68px)] z-30 inline-flex size-14 items-center justify-center rounded-2xl bg-accent text-accent-fg shadow-pop transition-transform duration-[var(--dur-1)] active:scale-95">
      <SquarePen className="size-5" />
    </button>
  );
}

/** 全局副作用：实时连接、未读基线、标签页标题、旧别名迁移、快捷键。 */
function Effects() {
  const qc = useQueryClient();
  const nav = useNavigate();
  const rows = useThreads();
  const ms = useMachines();
  const seen = useUI((s) => s.seen);
  const started = useRef(false);
  const navRef = useRef(nav);
  navRef.current = nav;
  // 实时连接只在会话列表首次就绪时建立一次：游标此后由 Live 自己推进。
  // （不能随 rows.data 变化重连——列表补拉拿到的服务端游标可能越过页面还没收到的事件，重连后那些事件就永远补不回来，例如断网恢复时的 refetchOnReconnect。）
  const ready = !!rows.data;
  useEffect(() => {
    if (!ready || started.current) return;
    const list = qc.getQueryData<{ threads: ThreadRow[] }>(qk.threads(""))?.threads ?? [];
    started.current = true;
    // 第一次用新版：现有会话都算已读（不然全是未读）
    let hasSeen = true;
    try { hasSeen = localStorage.getItem("dispatch-seen") != null; } catch { hasSeen = true; }
    if (!hasSeen) for (const r of list) useUI.getState().markSeen(r.thread_id, r.cursor);
    const cursor = list.reduce((a, r) => Math.max(a, r.cursor), 0);
    const c = connectLive(qc, cursor, { onNavigate: (t) => navRef.current(`/t/${encodeURIComponent(t)}`) });
    return () => { c.stop(); started.current = false; };
  }, [ready, qc]);
  // 透传机器：后台轮询 live 最新 assistant id；正在看的那台由 ThreadView 负责，记已读
  const { pathname } = useLocation();
  const curMid = useMemo(() => {
    const m = /^\/m\/([^/]+)/.exec(pathname);
    if (m?.[1]) return decodeURIComponent(m[1]);
    const t = /^\/t\/([^/]+)/.exec(pathname)?.[1];
    if (!t) return undefined;
    const id = decodeURIComponent(t);
    return rows.data?.find((r) => r.thread_id === id || r.latest_turn_id === id)?.machine_id;
  }, [pathname, rows.data]);
  const passIds = usePassthroughIds();
  useLivePoll(passIds, curMid);
  useMarkLiveSeen(curMid, passIds);
  const lu = useLiveCtx();
  useEffect(() => { setUnreadBadges(unreadCount(rows.data ?? [], seen, undefined, lu), awaitingCount(rows.data ?? [])); }, [rows.data, seen, lu]);
  useVersionCheck();
  useEffect(() => { if (ms.data) void migrateLocalAliases(qc, ms.data); }, [ms.data, qc]);
  const keys = useKeys();
  useHotkeys(keys);
  return null;
}

function useKeys() {
  const nav = useNavigate();
  const qc = useQueryClient();
  const loc = useLocation();
  const cur = useCurrentMachine();
  const names = useNames();
  const rows = useThreads();
  const lu = useLiveCtx();
  return useMemo(() => {
    const list = (rows.data ?? []).filter((r) => !cur || r.machine_id === cur);
    const tid = /^\/t\/([^/]+)/.exec(loc.pathname)?.[1];
    const step = (d: number) => {
      if (!list.length) return;
      const i = list.findIndex((r) => r.thread_id === decodeURIComponent(tid ?? ""));
      const n = list[(i + d + list.length) % list.length] ?? list[0];
      if (n) nav(`/t/${encodeURIComponent(n.thread_id)}`);
    };
    const mstep = (d: number) => {
      const ids = names.list.filter((m) => !m.removed_at && m.registered).map((m) => m.id);
      if (!ids.length) return;
      const i = cur ? ids.indexOf(cur) : -1;
      const next = ids[(i + d + ids.length) % ids.length] as string;
      // 直接打开它最该看的会话（不经 /m/:mid 再跳一次：两次跳转之间按的键会被后一次跳转覆盖）
      const best = pickThread(rows.data ?? [], next);
      nav(best ? `/t/${encodeURIComponent(best.thread_id)}` : `/m/${encodeURIComponent(next)}`);
    };
    return {
      "mod+k": () => useUI.getState().setPalette(true),
      "/": () => (document.querySelector<HTMLInputElement>("[data-search]"))?.focus(),
      n: () => nav(cur ? `/m/${encodeURIComponent(cur)}/new` : "/new"),
      j: () => step(1), k: () => step(-1), "]": () => mstep(1), "[": () => mstep(-1),
      "g o": () => nav("/"), t: cycleTheme,
      r: () => { void qc.invalidateQueries(); toast.message("已刷新"); }, "?": () => useUI.getState().setHelp(true),
      "shift+Escape": () => {
        const unread = list.filter((r) => !r.deleted && !r.archived && isUnread(r, useUI.getState().seen, lu));
        const liveMids = [...lu.unread].filter((m) => !cur || m === cur);
        const n = unread.length + liveMids.filter((m) => !lu.anchor.has(m)).length;
        if (!n) { toast.message("没有未读会话"); return; }
        useUI.getState().markAllSeen(unread.filter((r) => !lu.pass.has(r.machine_id)).map((r) => ({ thread_id: r.thread_id, cursor: r.cursor })));
        useLive.getState().markAllSeen(liveMids);
        toast.message(`已标已读 ${n} 个会话`);
      },
    };
  }, [nav, qc, loc.pathname, cur, names.list, rows.data, lu]);
}

function Root() {
  // 空闲预取：菜单 / 对话框实现块（首屏不下载，用户第一次点开前已就绪）
  useEffect(() => {
    const w = window as Window & { requestIdleCallback?: (f: () => void, o?: { timeout: number }) => number };
    const go = () => {
      void menuModule.load();
      void dialogModule.load();
      void import("@/components/thread/ThreadView");
      void import("@/lib/livePipe").then(({ fetchLiveHistory, liveVersionCache, liveSeqCache, setLiveMsgsCache, touchLiveMsgsCache }) => {
        for (const mid of ["agent-alpha", "agent-beta"]) {
          const v = liveVersionCache.get(mid);
          void fetchLiveHistory(mid, v).then((res) => {
            if (!res.ok) return;
            if (res.version) liveVersionCache.set(mid, res.version);
            if (res.seq != null) liveSeqCache.set(mid, res.seq);
            if (res.changed !== false && res.length > 0) setLiveMsgsCache(mid, res);
            else if (res.changed === false) touchLiveMsgsCache(mid);
          });
        }
      }).catch(() => {});
    };
    if (w.requestIdleCallback) w.requestIdleCallback(go, { timeout: 1500 }); else setTimeout(go, 300);
  }, []);
  const palette = useUI((s) => s.paletteOpen);
  const help = useUI((s) => s.helpOpen);
  const theme = useUI((s) => s.theme);
  return (
    <Tip.Provider delayDuration={350}>
      <Effects />
      <Shell />
      <ConfirmHost />
      <ManualCopy />
      <Suspense>{palette ? <Palette /> : null}{help ? <Help /> : null}</Suspense>
      <Suspense><Toaster position="bottom-center" theme={theme} closeButton richColors={false} gap={8} offset={20} visibleToasts={4} /></Suspense>
    </Tip.Provider>
  );
}

/** 换机器 / 换会话时整页重挂：组件内状态（发送中的气泡、草稿缓冲、展开状态、滚动位置）不会串到另一台机器或另一个会话里。 */
function KeyedNewSession() { const { mid = "" } = useParams(); return <NewSession key={mid} />; }
function KeyedThreadView() { const { tid = "" } = useParams(); return <ThreadView key={tid} />; }

export function RouteErrorBoundary() {
  const error = useRouteError();
  const msg = error instanceof Error ? error.message : String(error);
  return (
    <div className="flex h-screen w-full items-center justify-center p-4">
      <div className="flex max-w-md flex-col items-center gap-3 rounded-2xl border border-line bg-panel p-6 text-center shadow-lg">
        <h2 className="text-headline font-semibold text-bad">页面遇到轻微异常</h2>
        <p className="text-body-sm text-muted break-words">{msg}</p>
        <button
          type="button"
          onClick={() => window.location.reload()}
          className="tap mt-2 rounded-xl bg-accent px-4 py-2 font-medium text-white shadow-xs hover:opacity-90 active:scale-95"
        >
          刷新并恢复页面
        </button>
      </div>
    </div>
  );
}

export const routes = [
  {
    path: "/", element: <Root />,
    errorElement: <RouteErrorBoundary />,
    children: [
      { index: true, element: <Overview /> },
      { path: "all", element: <Overview /> },
      { path: "new", element: <NewPick /> },
      { path: "m/:mid", element: <MachineFollow /> },
      { path: "m/:mid/new", element: <Suspense fallback={<Loading />}><KeyedNewSession /></Suspense> },
      { path: "m/:mid/info", element: <Suspense fallback={<Loading />}><MachineDetail /></Suspense> },
      { path: "t/:tid", element: <Suspense fallback={<Loading />}><KeyedThreadView /></Suspense> },
      { path: "*", element: <Navigate to="/" replace /> },
    ],
  },
];

export function App({ qc, router = createHashRouter(routes) }: { qc: QueryClient; router?: ReturnType<typeof createHashRouter> }) {
  return <QueryClientProvider client={qc}><RouterProvider router={router} /></QueryClientProvider>;
}
