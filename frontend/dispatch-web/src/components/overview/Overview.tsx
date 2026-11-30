import type { ReactNode } from "react";
import { Link, useNavigate } from "react-router";
import { Activity, AlertTriangle, CheckCircle2, CircleHelp, Clock, RefreshCw, Server, Zap } from "lucide-react";
import type { FeedItem } from "@/lib/types";
import { mState, protoLabel } from "@/lib/machine";
import { previewText } from "@/lib/reducer";
import { ago, clock, full } from "@/lib/time";
import { cn } from "@/lib/util";
import { useNames, useOverview, useThreads } from "@/data/queries";
import { useUI } from "@/store/ui";
import { Avatar, cardCls, Dot, Empty, Pill, SectionLabel, Skel } from "@/components/ui/misc";
import { Button } from "@/components/ui/button";
import { ConnBadge } from "@/app/ConnBadge";
import { HarkLine } from "@/components/machines/HarkAccount";
import { FleetSection } from "@/components/fleet/FleetSection";

const KIND: Record<string, string> = { output: "回复", user: "你", progress: "进度", status: "状态", system: "系统", error: "报错", decision: "待决策", decision_answer: "已答",
  decision_expired: "过期", child: "委托", child_done: "子会话", relay: "Hark", relay_progress: "Hark", file: "附件", blocks: "卡片" };
const TONE: Record<string, string> = { error: "bad", decision: "awaiting", decision_answer: "ok", child_done: "ok", relay: "hark", relay_progress: "hark", output: "run" };

/** 指标卡（Vercel 式）：小号灰标签 + 大号等宽数字；有状态时只给图标与数字上色，卡片本身保持中性。 */
function Stat({ icon, label, value, tone, to }: { icon: ReactNode; label: string; value: ReactNode; tone?: string; to?: string }) {
  const body = (
    <>
      <div className="flex items-center gap-1.5 text-body-sm font-medium text-muted"><span className={cn("inline-flex [&_svg]:size-3.5", tone ?? "text-faint")}>{icon}</span>{label}</div>
      <div className={cn("tnum mt-2 text-display font-semibold", tone)}>{value}</div>
    </>
  );
  return to ? <Link to={to} className={cn(cardCls({ interactive: true }), "block p-3.5")}>{body}</Link> : <div className={cn(cardCls(), "p-3.5")}>{body}</div>;
}

export function FeedRow({ f }: { f: FeedItem }) {
  const names = useNames();
  const nm = names.name(f.machine_id);
  return (
    <li>
      <Link to={`/t/${encodeURIComponent(f.thread_id)}`} className="tap flex items-start gap-2.5 px-3.5 py-2.5 outline-none transition-colors duration-[var(--dur-1)] hover:bg-hover focus-visible:bg-hover">
        <Avatar id={f.machine_id} name={nm} size="xs" />
        <span className="min-w-0 flex-1">
          {/* 机器名单行省略（长名如 tiger-smartbroproton 曾被 flex 压缩后在连字符处断成两行），悬停看全名；标签不收缩；标题吃剩余宽度 */}
          <span className="flex min-w-0 items-center gap-1.5 text-body-sm whitespace-nowrap text-muted">
            <span className="max-w-[45%] shrink-0 truncate font-medium text-fg-2" title={nm === f.machine_id ? nm : `${nm}（${f.machine_id}）`} data-testid="feed-name">{nm}</span>
            <Pill tone={TONE[f.kind] ?? "info"} className="h-[18px] shrink-0 rounded-md px-1.5 text-caption">{KIND[f.kind] ?? f.kind}</Pill>
            <span className="min-w-0 flex-1 truncate" title={f.title}>{f.title}</span>
          </span>
          <span className="mt-0.5 block truncate text-body text-fg-2" title={previewText(f)}>{previewText(f)}</span>
        </span>
        <time className="tnum shrink-0 pt-px text-caption text-faint" title={full(f.created_at)}>{clock(f.created_at)}</time>
      </Link>
    </li>
  );
}

export function Overview() {
  const nav = useNavigate();
  const ov = useOverview();
  const names = useNames();
  const rows = useThreads();
  const conn = useUI((s) => s.conn);
  if (ov.isError) return <Empty className="h-full" icon={<AlertTriangle />} title="总览加载失败" sub={(ov.error as Error).message} action={<Button onClick={() => void ov.refetch()}><RefreshCw />重试</Button>} />;
  const s = ov.data?.stats;
  const ms = names.list.filter((m) => !m.removed_at);
  const awaiting = (rows.data ?? []).filter((r) => r.awaiting > 0 && !r.archived);
  const failed = (rows.data ?? []).filter((r) => r.status === "failed" && !r.archived).slice(0, 6);
  const running = (rows.data ?? []).filter((r) => (r.status === "running" || r.status === "queued") && !r.archived).slice(0, 8);
  return (
    <div className="scroll-thin h-full overflow-y-auto">
      <div className="mx-auto max-w-6xl space-y-7 px-4 py-5 md:px-8 md:py-8">
        <div className="flex items-center gap-3">
          <div className="min-w-0 flex-1">
            <h1 className="text-headline font-semibold">总览</h1>
            <p className="mt-0.5 hidden text-body text-muted sm:block">机器、会话与实时事件一屏看清</p>
          </div>
          <ConnBadge />
          <Button s="sm" onClick={() => void ov.refetch()} aria-label="刷新总览"><RefreshCw className={cn(ov.isFetching && "animate-spin")} />刷新</Button>
        </div>
        <div className="grid grid-cols-2 gap-3 sm:grid-cols-3 lg:grid-cols-6">
          {s ? (
            <>
              <Stat icon={<Server />} label="就绪机器" value={<>{Math.max(s.machines_live, ms.filter((m) => mState(m, names.fetchedAt).live).length)}<span className="text-body-lg font-normal text-muted"> / {s.machines_registered}</span></>} />
              <Stat icon={<Activity />} label="进行中会话" value={s.sessions_running} tone={s.sessions_running ? "text-run" : undefined} to="/all" />
              <Stat icon={<CircleHelp />} label="待决策" value={s.decisions_open} tone={s.decisions_open ? "text-accent-ink" : undefined} />
              <Stat icon={<Clock />} label="待处理" value={s.turns_queued} tone={s.turns_queued ? "text-warn" : undefined} />
              <Stat icon={<AlertTriangle />} label="24h 失败" value={s.failed_24h} tone={s.failed_24h ? "text-bad" : undefined} />
              <Stat icon={<CheckCircle2 />} label="24h 完成" value={s.done_24h} tone="text-ok" />
            </>
          ) : [0, 1, 2, 3, 4, 5].map((i) => <Skel key={i} className="h-[86px] rounded-xl" />)}
        </div>
        <FleetSection />
        <div className="grid grid-cols-1 gap-7 lg:grid-cols-[minmax(0,1.35fr)_minmax(0,1fr)]">
          <div className="space-y-7">
            <section>
              <SectionLabel>机器 · {ms.length}</SectionLabel>
              <div className="grid grid-cols-1 gap-3 sm:grid-cols-2">
                {ms.length ? ms.map((m) => {
                  const st = mState(m, names.fetchedAt);
                  return (
                    <button key={m.id} type="button" onClick={() => nav(`/m/${encodeURIComponent(m.id)}/info`)} title={`${names.name(m.id)}：${st.label}`}
                      className={cn(cardCls({ interactive: true }), "flex min-w-0 items-center gap-3 p-3.5 text-left")}>
                      <Avatar id={m.id} name={names.name(m.id)} st={st.dot} />
                      {/* 名字与状态各占整行（卡片窄时协议标签挤在右侧会把 restart-box、「未接入 · Tailnet 在线」截断）；协议与执行数放第三行 */}
                      <span className="min-w-0 flex-1">
                        <span className="block truncate text-body-lg font-medium">{names.name(m.id)}</span>
                        {m.registered ? <HarkLine m={m} /> : null}
                        <span className="block truncate text-body-sm text-muted">{st.label}</span>
                        <span className="mt-1 flex flex-wrap items-center gap-x-2 gap-y-0.5">
                          <Pill tone={m.protocol === 2 || m.upgraded ? "ok" : "warn"} className="h-[18px] text-caption">{protoLabel(m)}</Pill>
                          {m.current?.running || m.current?.queued ? <span className="tnum text-body-sm text-muted">工作中 {m.current?.running ?? 0} · 发送中 {m.current?.queued ?? 0}</span> : null}
                        </span>
                      </span>
                    </button>
                  );
                }) : names.list.length || !ov.data ? <Skel className="h-16 rounded-xl" /> : <div className="text-body text-muted">还没有机器接入</div>}
              </div>
            </section>
            <ListBlock title="待决策" empty="没有等你拍板的事" rows={awaiting.map((r) => ({ id: r.thread_id, mid: r.machine_id, title: r.title, sub: r.preview?.text ?? "", tone: "awaiting", at: r.last_activity }))} />
            <ListBlock title="进行中" empty="现在没有在跑的会话" rows={running.map((r) => ({ id: r.thread_id, mid: r.machine_id, title: r.title, sub: r.preview?.text ?? "", tone: r.status, at: r.last_activity }))} />
            <ListBlock title="最近失败" empty="最近没有失败" rows={failed.map((r) => ({ id: r.thread_id, mid: r.machine_id, title: r.title, sub: r.preview?.text ?? "", tone: "failed", at: r.last_activity }))} />
          </div>
          <section className="min-w-0">
            <SectionLabel extra={<span className="inline-flex items-center gap-1.5 text-caption font-normal text-faint"><Dot s={conn.mode === "sse" ? "ok" : conn.mode === "poll" ? "stale" : "idle"} pulse={conn.mode === "sse"} className="size-1.5" />{conn.mode === "sse" ? "实时推送中" : conn.mode === "poll" ? "长轮询中" : "重连中…"}</span>}>
              <span className="inline-flex items-center gap-1.5"><Zap className="size-3.5" />实时事件</span>
            </SectionLabel>
            <ul className={cn(cardCls(), "divide-y divide-line overflow-hidden")} aria-live="polite" aria-label="实时事件">
              {ov.data ? (ov.data.feed.length ? ov.data.feed.map((f) => <FeedRow key={f.id} f={f} />) : <li className="p-6 text-center text-body text-muted">还没有事件</li>)
                : [0, 1, 2, 3, 4].map((i) => <li key={i} className="flex gap-2.5 px-3.5 py-3"><Skel className="size-5 rounded-full" /><div className="flex-1 space-y-1.5"><Skel className="h-3 w-1/2" /><Skel className="h-3 w-4/5" /></div></li>)}
            </ul>
          </section>
        </div>
      </div>
    </div>
  );
}

function ListBlock({ title, empty, rows }: { title: string; empty: string; rows: { id: string; mid: string; title: string; sub: string; tone: string; at: string }[] }) {
  const names = useNames();
  return (
    <section>
      <SectionLabel>{title} · {rows.length}</SectionLabel>
      {rows.length ? (
        <ul className={cn(cardCls(), "divide-y divide-line overflow-hidden")}>
          {rows.map((r) => (
            <li key={r.id}><Link to={`/t/${encodeURIComponent(r.id)}`} className="tap flex items-center gap-3 px-3.5 py-2.5 outline-none transition-colors duration-[var(--dur-1)] hover:bg-hover focus-visible:bg-hover">
              <Dot s={r.tone} pulse={r.tone === "running"} />
              <span className="min-w-0 flex-1"><span className="block truncate text-body font-medium">{r.title}</span><span className="block truncate text-body-sm text-muted">{names.name(r.mid)} · {r.sub}</span></span>
              <time className="tnum shrink-0 text-caption text-faint">{ago(r.at)}</time>
            </Link></li>
          ))}
        </ul>
      ) : <div className="flex items-center justify-center gap-2 rounded-xl border border-dashed border-line-2 px-4 py-5 text-center text-body-sm text-muted"><CheckCircle2 className="size-4 text-faint" />{empty}</div>}
    </section>
  );
}
