// ⌘K 全局搜索与跳转（cmdk，懒加载）：会话（本地即时）+ 服务端全文（轮次/消息/附件）+ 机器 + 操作。
import { useEffect, useMemo, useState } from "react";
import { Command } from "cmdk";
import { useNavigate } from "react-router";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import { History, Keyboard, LayoutDashboard, Loader2, MessagesSquare, Moon, RefreshCw, Search, Server, SquarePen } from "lucide-react";
import { api } from "@/lib/api";
import { matches } from "@/lib/sessions";
import { ago } from "@/lib/time";
import { useNames, useThreads } from "@/data/queries";
import { useUI } from "@/store/ui";
import { Avatar, Dot, Kbd } from "@/components/ui/misc";
import { Dialog } from "@/components/ui/dialog";

const ACTIONS = [
  { v: "a:overview", label: "总览", kw: "overview home", k: "g o", icon: <LayoutDashboard /> },
  { v: "a:new", label: "新会话…", kw: "new session 新会话", k: "n", icon: <SquarePen /> },
  { v: "a:theme", label: "切换主题", kw: "theme dark light 深色 浅色", k: "t", icon: <Moon /> },
  { v: "a:refresh", label: "刷新全部", kw: "refresh reload", k: "r", icon: <RefreshCw /> },
  { v: "a:keys", label: "快捷键与接入协议", kw: "help keys protocol 帮助", k: "?", icon: <Keyboard /> },
  { v: "a:classic", label: "打开旧版界面（ui3）", kw: "classic old legacy 旧版", k: "", icon: <History /> },
];

export default function Palette() {
  const open = useUI((s) => s.paletteOpen);
  const setOpen = useUI((s) => s.setPalette);
  const nav = useNavigate();
  const qc = useQueryClient();
  const names = useNames();
  const rows = useThreads();
  const [q, setQ] = useState("");
  const [dq, setDq] = useState("");
  useEffect(() => { const t = setTimeout(() => setDq(q.trim()), 220); return () => clearTimeout(t); }, [q]);
  useEffect(() => { if (!open) setQ(""); }, [open]);
  const srv = useQuery({ queryKey: ["search", dq], queryFn: ({ signal }) => api.search(dq, signal), enabled: open && dq.length >= 2, staleTime: 30_000 });
  const local = useMemo(() => (rows.data ?? []).filter((r) => matches(r, q, names.name)).slice(0, q ? 12 : 6), [rows.data, q, names.name]);
  const go = (to: string) => { setOpen(false); nav(to); };
  const known = new Set(local.map((r) => r.thread_id));
  const hits = (srv.data?.events ?? []).filter((e) => !known.has(e.thread_id)).slice(0, 8);
  const turns = (srv.data?.turns ?? []).filter((t) => !known.has(t.thread_id)).slice(0, 6);
  const ql = q.trim().toLowerCase();
  const machines = names.list.filter((m) => !m.removed_at && (!ql || [m.id, m.display_name, m.alias ?? ""].join(" ").toLowerCase().includes(ql))).slice(0, 6);
  const actions = ACTIONS.filter((a) => !ql || (a.label + " " + a.kw).toLowerCase().includes(ql));
  // 选中项：结果变化（含服务端全文结果晚到）时总是回到第一条结果——否则 cmdk 会停在先出现的「操作」上，回车跳去总览
  const order = [...local.map((r) => "t:" + r.thread_id), ...turns.map((t) => "st:" + t.id), ...hits.map((e) => "se:" + e.id), ...machines.map((m) => "m:" + m.id), ...actions.map((a) => a.v)];
  const sig = order.join("|");
  const [sel, setSel] = useState("");
  useEffect(() => { setSel(order[0] ?? ""); }, [sig]); // eslint-disable-line react-hooks/exhaustive-deps
  const run = (v: string) => {
    if (v === "a:classic") { setOpen(false); location.assign(location.pathname + "?ui=classic"); }
    else if (v === "a:overview") go("/");
    else if (v === "a:new") go("/new");
    else if (v === "a:theme") { useUI.getState().cycleTheme(); setOpen(false); }
    else if (v === "a:refresh") { void qc.invalidateQueries(); setOpen(false); }
    else { setOpen(false); useUI.getState().setHelp(true); }
  };
  // Raycast / Linear 式：行高 40、圆角 8、选中行浅底 + 左侧强调条；组标题小号灰字；底部操作提示
  const item = "tap relative flex min-h-10 cursor-default items-center gap-3 rounded-lg px-2.5 py-1.5 text-body text-fg-2 outline-none select-none aria-selected:bg-hover aria-selected:text-fg aria-selected:before:absolute aria-selected:before:inset-y-2 aria-selected:before:-left-1.5 aria-selected:before:w-[3px] aria-selected:before:rounded-full aria-selected:before:bg-accent [&_svg]:size-4 [&_svg]:shrink-0 [&_svg]:text-muted";
  const head = "[&_[cmdk-group-heading]]:px-2.5 [&_[cmdk-group-heading]]:pt-3 [&_[cmdk-group-heading]]:pb-1.5 [&_[cmdk-group-heading]]:text-caption [&_[cmdk-group-heading]]:font-medium [&_[cmdk-group-heading]]:text-faint";
  return (
    <Dialog open={open} onOpenChange={setOpen} title="搜索与跳转" wide motion={false} className="top-[12vh] max-w-[640px] translate-y-0 overflow-hidden rounded-2xl p-0 data-[state=open]:animate-[dsp-pop-in_var(--dur-2)_var(--ease-out)] sm:p-0 [&>div:first-child]:hidden">
      <Command shouldFilter={false} value={sel} onValueChange={setSel} label="搜索与跳转" loop className="flex max-h-[min(72vh,560px)] flex-col">
        <div className="flex items-center gap-2.5 border-b border-line px-4">
          {srv.isFetching ? <Loader2 className="size-4 shrink-0 animate-spin text-faint" /> : <Search className="size-4 shrink-0 text-faint" />}
          <Command.Input autoFocus value={q} onValueChange={setQ} placeholder="搜会话、消息、附件、机器…" className="h-[52px] flex-1 bg-transparent text-body-lg outline-none placeholder:text-faint" />
          <Kbd>Esc</Kbd>
        </div>
        <Command.List className={"scroll-thin min-h-0 flex-1 overflow-y-auto px-2 pb-2 " + head}>
          <Command.Empty className="flex flex-col items-center gap-1 px-6 py-10 text-center text-body text-muted"><Search className="mb-1 size-5 text-faint" />{srv.isFetching ? "搜索中…" : "没有结果"}</Command.Empty>
          {local.length ? (
            <Command.Group heading="会话">
              {local.map((r) => (
                <Command.Item key={r.thread_id} value={"t:" + r.thread_id} onSelect={() => go(`/t/${encodeURIComponent(r.thread_id)}`)} className={item}>
                  <Avatar id={r.machine_id} name={names.name(r.machine_id)} size="xs" /><span className="min-w-0 flex-1 truncate font-medium">{r.title}</span>
                  <span className="max-w-[40%] shrink-0 truncate text-body-sm text-faint">{names.name(r.machine_id)} · {ago(r.last_activity)}</span>
                </Command.Item>
              ))}
            </Command.Group>
          ) : null}
          {hits.length || turns.length ? (
            <Command.Group heading="全文搜索">
              {turns.map((t) => (
                <Command.Item key={"st" + t.id} value={"st:" + t.id} onSelect={() => go(`/t/${encodeURIComponent(t.thread_id || t.id)}`)} className={item}>
                  <Dot s={t.status} /><span className="min-w-0 flex-1 truncate">{t.title}</span><span className="text-body-sm text-muted">{names.name(t.machine_id)}</span>
                </Command.Item>
              ))}
              {hits.map((e) => (
                <Command.Item key={"se" + e.id} value={"se:" + e.id} onSelect={() => go(`/t/${encodeURIComponent(e.thread_id)}`)} className={item}>
                  <MessagesSquare /><span className="min-w-0 flex-1"><span className="block truncate">{e.snippet}</span><span className="block truncate text-body-sm text-muted">{e.title} · {names.name(e.machine_id)}</span></span>
                </Command.Item>
              ))}
            </Command.Group>
          ) : null}
          {machines.length ? (
            <Command.Group heading="机器">
              {machines.map((m) => (
                <Command.Item key={"m" + m.id} value={"m:" + m.id} onSelect={() => go(`/m/${encodeURIComponent(m.id)}`)} className={item}>
                  <Server /><span className="flex-1 truncate">{names.name(m.id)}</span>{m.registered ? <span className="text-body-sm text-muted">打开会话</span> : <span className="text-body-sm text-faint">未接入</span>}
                </Command.Item>
              ))}
            </Command.Group>
          ) : null}
          {actions.length ? (
            <Command.Group heading="操作">
              {actions.map((a) => (
                <Command.Item key={a.v} value={a.v} onSelect={() => run(a.v)} className={item}>{a.icon}<span className="flex-1">{a.label}</span>{a.k ? <span className="flex gap-1">{a.k.split(" ").map((x, i) => <Kbd key={i}>{x.toUpperCase()}</Kbd>)}</span> : null}</Command.Item>
              ))}
            </Command.Group>
          ) : null}
        </Command.List>
        <div className="flex items-center gap-4 border-t border-line bg-panel-2 px-4 py-2 text-caption text-faint" aria-hidden>
          <span className="flex items-center gap-1.5"><Kbd>↑</Kbd><Kbd>↓</Kbd>选择</span>
          <span className="flex items-center gap-1.5"><Kbd>↵</Kbd>打开</span>
          <span className="flex items-center gap-1.5"><Kbd>Esc</Kbd>关闭</span>
          <span className="ml-auto">输入 2 个字以上搜全文</span>
        </div>
      </Command>
    </Dialog>
  );
}
