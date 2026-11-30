// 消息流条目渲染：短气泡（我 / 机器 / Hark）+ 卡片（blocks、附件、决策、子会话），系统事件为细行。
import { memo, useRef, useState, type ReactNode } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { AlertTriangle, ArrowUpRight, Ban, Check, CheckCheck, ChevronDown, ChevronRight, Clock, Copy, GitBranch, Globe, Loader2, RotateCw, X } from "lucide-react";
import { toast } from "@/lib/toast";
import type { Item, Receipt } from "@/lib/thread";
import type { FileMeta } from "@/lib/types";
import { clock, full } from "@/lib/time";
import { cn } from "@/lib/util";
import { copyText } from "@/lib/copy";
import type { Pending } from "@/store/ui";
import { cancelTurn } from "@/data/actions";
import { Markdown } from "@/components/md/Markdown";
import { CardList } from "@/components/cards/registry";
import { Attachments } from "@/components/cards/files";
import { DecisionCard, DecisionRef } from "@/components/cards/Decision";
import { Avatar, Dot, Pill, STATUS } from "@/components/ui/misc";

export interface Ctx { thread: string; name: (id: string) => string; pickup?: (id: string) => string; files: Map<string, FileMeta>; raw: boolean; jumpTo?: (qid: string) => void; pinned?: Set<string>; passthrough?: (id: string) => boolean }

export const decisionFrom = (it: Extract<Item, { t: "decision" }>, name: (id: string) => string) =>
  it.turn.kind === "relay" || it.d.from === "hark" ? "来源 Hark · 经 " + name(it.turn.relay?.via || it.turn.machine_id) : name(it.turn.machine_id);

/** 待答的卡在会话顶部置顶，原位置只留指引行；已答 / 过期 / 关闭的留在原位置（禁用并写明原因）。 */
function DecisionSlot({ it, ctx }: { it: Extract<Item, { t: "decision" }>; ctx: Ctx }) {
  if (ctx.jumpTo && ctx.pinned?.has(it.turn.id + "\u0000" + it.d.qid)) { const j = ctx.jumpTo; return <div className="pl-9.5"><DecisionRef d={it.d} onJump={() => j(it.d.qid)} /></div>; }
  return (
    <div className="msg-in my-3 pl-9.5">
      <DecisionCard thread={ctx.thread} turn={it.turn} d={it.d} state={it.state} at={it.at} reason={it.reason} from={decisionFrom(it, ctx.name)} />
    </div>
  );
}

async function doCopy(text: string, what: string) {
  const how = await copyText(text, what);
  if (how !== "manual") toast.success(what + "已复制");
}

/** 长按（触屏 500ms）复制；桌面 hover 出复制按钮。 */
function useLongPress(text: string, what: string) {
  const t = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  const clear = () => clearTimeout(t.current);
  return {
    onTouchStart: () => { clear(); t.current = setTimeout(() => { navigator.vibrate?.(10); void doCopy(text, what); }, 500); },
    onTouchEnd: clear, onTouchMove: clear, onTouchCancel: clear,
  };
}

function CopyBtn({ text, what }: { text: string; what: string }) {
  return (
    <button type="button" onClick={() => void doCopy(text, what)} aria-label={"复制" + what}
      className="tap inline-flex h-6 items-center gap-1 rounded-md px-1.5 text-body-sm text-faint opacity-0 transition-[opacity,background-color,color] duration-[var(--dur-1)] group-hover:opacity-100 focus-visible:opacity-100 hover:bg-hover hover:text-fg [@media(pointer:coarse)]:hidden">
      <Copy className="size-3.5" />复制
    </button>
  );
}

const RCPT: Record<Receipt["tone"], { i: ReactNode; c: string }> = {
  q: { i: <Clock />, c: "text-warn" }, s: { i: <Check />, c: "text-muted" }, r: { i: <CheckCheck />, c: "text-run" },
  d: { i: <CheckCheck />, c: "text-ok" }, f: { i: <AlertTriangle />, c: "text-bad" }, c: { i: <Ban />, c: "text-faint" },
};
export function ReceiptLine({ r }: { r: Receipt }) {
  const x = RCPT[r.tone];
  return <div className={cn("mt-1 flex items-center justify-end gap-1 text-caption [&_svg]:size-3.5", x.c)} aria-label={"消息状态：" + r.text}>{x.i}{r.text}</div>;
}

export function MeBubble({ text, at, first, receipt, pending, note, noteSpin, onRetry, onDrop, onEdit }: {
  text: string; at: string | number; first: boolean; receipt?: Receipt | null; pending?: Pending; note?: string; noteSpin?: boolean; onRetry?: () => void; onDrop?: () => void; onEdit?: () => void;
}) {
  const lp = useLongPress(text, "这条消息");
  return (
    <div className={cn("group msg-in flex justify-end gap-2.5 pl-10 md:pl-24", first ? "mt-4" : "mt-1")} data-sender="me">
      <div className="flex min-w-0 max-w-[min(680px,100%)] flex-col items-end">
        {first ? <div className="mb-1 flex items-center gap-2 text-body-sm text-muted"><CopyBtn text={text} what="这条消息" /><time className="tnum text-faint" title={full(at)}>{clock(at)}</time><span className="font-medium text-fg-2">你</span></div> : null}
        <div {...lp} className={cn("rounded-2xl rounded-tr-md bg-me px-3.5 py-2 text-body-lg leading-relaxed whitespace-pre-wrap break-words text-me-fg shadow-sm select-text transition-opacity duration-[var(--dur-2)]",
          pending?.state === "sending" && "opacity-70", pending?.state === "failed" && "bg-bad text-bad-fg")}>{text}</div>
        {note ? <div className="mt-1 flex items-center gap-1 text-caption text-muted">{noteSpin ? <Loader2 className="size-3.5 animate-spin" /> : null}{note}</div> : null}
        {pending?.state === "sending" ? <div className="mt-1 flex items-center gap-1 text-caption text-muted"><Loader2 className="size-3.5 animate-spin" />发送中…</div> : null}
        {pending?.state === "failed" ? (
          <div role="alert" className="mt-1 flex flex-wrap items-center justify-end gap-x-2 text-body-sm text-bad">
            <span>发送失败：{pending.err}</span>
            <button type="button" className="tap font-medium underline" onClick={onRetry}><RotateCw className="mr-0.5 inline size-3" />重试</button>
            <button type="button" className="tap underline" onClick={onEdit}>放回输入框</button>
            <button type="button" className="tap underline" onClick={onDrop}>丢弃</button>
          </div>
        ) : null}
        {receipt && !pending ? <ReceiptLine r={receipt} /> : null}
      </div>
      <div className="w-7 shrink-0">{first ? <Avatar id="me" name="我" size="sm" kind="me" /> : null}</div>
    </div>
  );
}

function AgentShell({ who, mid, name, at, first, kind, children, copy }: { who: string; mid: string; name: string; at: string; first: boolean; kind?: "hark"; children: ReactNode; copy: string }) {
  return (
    <div className={cn("group msg-in flex gap-2.5 pr-4 md:pr-16", first ? "mt-4" : "mt-1")} data-sender={who}>
      <div className="w-7 shrink-0">{first ? <Avatar id={mid} name={name} size="sm" kind={kind} /> : null}</div>
      <div className="min-w-0 max-w-[min(760px,100%)] flex-1">
        {first ? (
          <div className="mb-1 flex items-center gap-2 text-body-sm text-muted">
            <span className={cn("min-w-0 truncate font-medium", kind === "hark" ? "text-hark-ink" : "text-fg-2")} title={name}>{name}</span><time className="tnum shrink-0 text-faint" title={full(at)}>{clock(at)}</time><CopyBtn text={copy} what="这段回复" />
          </div>
        ) : null}
        {children}
      </div>
    </div>
  );
}

function AgentBubble({ text, mid, name, at, first, live, raw, kind, files }: { text: string; mid: string; name: string; at: string; first: boolean; live: boolean; raw: boolean; kind?: "hark"; files?: Map<string, FileMeta> }) {
  const lp = useLongPress(text, "这段回复");
  const hasText = text.trim().length > 0;
  return (
    <AgentShell who={kind ? "hark:" + mid : "ag:" + mid} mid={mid} name={name} at={at} first={first} kind={kind} copy={text}>
      <div {...lp} className={cn("w-fit max-w-full rounded-2xl rounded-tl-md border px-3.5 py-2 text-body-lg shadow-xs select-text",
        kind === "hark" ? "border-hark/25 bg-hark-soft" : "border-line bg-panel")}>
        {live && !hasText ? (
          <div className="flex items-center gap-2 py-0.5 text-body text-muted">
            <span className="typing shrink-0" role="status" aria-label={name + " 正在思考"}><i /><i /><i /></span>
            <span className="text-body-sm text-faint">正在思考与执行...</span>
          </div>
        ) : (
          <>
            <Markdown text={text} raw={raw} files={files} live={live} />
            {live ? <span aria-hidden className="ml-0.5 inline-block h-4 w-[2px] translate-y-0.5 rounded-full bg-accent anim-pulse" /> : null}
          </>
        )}
      </div>
    </AgentShell>
  );
}

export function EventRow({ tone, text, at }: { tone: string; text: string; at: string }) {
  return (
    <div className="msg-in my-1.5 flex items-center gap-2 pl-9.5 text-body-sm text-muted">
      <Dot s={tone === "run" ? "running" : tone === "ok" ? "done" : tone === "bad" ? "failed" : "cancelled"} pulse={tone === "run"} />
      <span className="min-w-0 flex-1 break-words">{text}</span><time className="tnum shrink-0 text-caption text-faint" title={full(at)}>{clock(at)}</time>
    </div>
  );
}

/** rt-1.6.0：接线员已回执、已转本机主 agent，等它接手。 */
export function HandoffCard({ it, ctx }: { it: Extract<Item, { t: "handoff" }>; ctx: Ctx }) {
  const h = it.turn.handoff;
  const late = !!h?.warned;
  return (
    <div role="status" className={cn("msg-in my-2 ml-9.5 flex gap-2.5 rounded-xl border px-3.5 py-3 text-body", late ? "border-warn/30 bg-warn-soft" : "border-line bg-panel shadow-xs")}>
      {late ? <Clock className="mt-0.5 size-4 shrink-0 text-warn" /> : <span className="typing mt-1 shrink-0" aria-hidden="true"><i /><i /><i /></span>}
      <div className="min-w-0">
        <div className="font-semibold">{late ? `${ctx.name(it.mid)} 准备中` : `${ctx.name(it.mid)} 思考中...`}</div>
        <div className="text-muted">{late ? "正在等待连接就绪，请稍候。" : "正在思考与生成回复..."}</div>
      </div>
    </div>
  );
}

function ChildCard({ it, ctx, depth }: { it: Extract<Item, { t: "child" }>; ctx: Ctx; depth: number }) {
  const qc = useQueryClient();
  const st = it.turn?.status ?? "queued";
  const active = st === "queued" || st === "running";
  const [open, setOpen] = useState(active || !!it.turn?.awaiting);
  const via = it.relay ? `Hark · 经 ${ctx.name(it.turn?.relay?.via || it.machine)} 浏览器中继 · 在它自己的 Hark 里问，原文回写` : `委托 → ${ctx.name(it.machine)}`;
  return (
    <div className={cn("msg-in my-2 ml-9.5 overflow-hidden rounded-xl border bg-panel shadow-xs", it.relay ? "border-hark/30" : "border-line", depth > 1 && "ml-3")}>
      <div className="flex items-center gap-2 px-3 py-2">
        <button type="button" onClick={() => setOpen(!open)} aria-expanded={open}
          className="tap flex min-w-0 flex-1 items-center gap-2 text-left">
          {open ? <ChevronDown className="size-4 shrink-0 text-muted" /> : <ChevronRight className="size-4 shrink-0 text-muted" />}
          {it.relay ? <Globe className="size-4 shrink-0 text-hark-ink" /> : <GitBranch className="size-4 shrink-0 text-muted" />}
          <span className="min-w-0 flex-1">
            {/* 折叠时单行省略（悬停 title 看全文），展开时整段显示（中继卡长标题） */}
            <span data-testid="child-title" title={it.title} className={cn("block text-body font-semibold", open ? "[overflow-wrap:anywhere]" : "truncate")}>{it.title}</span>
            <span className={cn("block truncate text-body-sm", it.relay ? "text-hark-ink" : "text-muted")}>{via}</span>
          </span>
        </button>
        {it.turn?.awaiting ? <Pill tone="awaiting">待决策</Pill> : null}
        <Pill tone={st}><Dot s={st} pulse={st === "running"} className="size-1.5" />{STATUS[st] ?? st}</Pill>
        {it.session ? <a href={it.session} target="_blank" rel="noopener noreferrer" aria-label="打开 Hark 会话" className="tap inline-flex size-7 items-center justify-center rounded-md text-muted hover:bg-hover hover:text-fg"><ArrowUpRight className="size-4" /></a> : null}
        {active && it.turn ? <button type="button" aria-label="停止子会话" onClick={() => void cancelTurn(qc, ctx.thread, it.childId, it.title)} className="tap inline-flex size-7 items-center justify-center rounded-md text-muted hover:bg-hover hover:text-bad"><X className="size-4" /></button> : null}
      </div>
      {open ? (
        <div className="border-t border-line bg-bg px-2 pt-1 pb-3">
          {it.items.length ? <ItemList items={it.items} ctx={ctx} depth={depth + 1} /> : <div className="px-2 py-3 text-body-sm text-muted">{it.turn ? "还没有输出" : "子会话详情不可见（可能没有权限或已被清理）"}</div>}
        </div>
      ) : null}
    </div>
  );
}

function sender(it: Item, ctx: Ctx): string {
  switch (it.t) {
    case "me": return "me";
    case "agent": case "blocks": case "files": return "ag:" + it.mid;
    case "relay": return "hark:" + it.turn.id;
    case "typing": return "ag:" + it.mid;
    case "event": case "decision": return "";
    default: return "|" + ctx.thread;
  }
}

export const ItemView = memo(function ItemView({ it, first, ctx, depth }: { it: Item; first: boolean; ctx: Ctx; depth: number }) {
  switch (it.t) {
    case "turn": {
      // 透传机器（服务端下发 passthrough）：没有轮次概念，不画轮次分割线
      const isLive = !!ctx.passthrough?.(it.turn.machine_id);
      if (isLive) return null;
      return (
        <div className="my-6 flex items-center gap-3 text-caption font-medium text-faint" role="separator">
          <span className="h-px flex-1 bg-line" /><span className="tnum rounded-full border border-line bg-panel px-2.5 py-0.5">第 {it.n} 轮 · {clock(it.turn.created_at)}</span><span className="h-px flex-1 bg-line" />
        </div>
      );
    }
    case "me": {
      const isLive = !!ctx.passthrough?.(it.turn?.machine_id ?? "");
      return <MeBubble text={it.text} at={it.at} first={first} receipt={isLive ? null : it.receipt} note={it.note} noteSpin={it.noteSpin} />;
    }
    case "agent": return <AgentBubble text={it.text} mid={it.mid} name={ctx.name(it.mid)} at={it.at} first={first} live={it.live} raw={ctx.raw} files={ctx.files} />;
    case "relay": return <AgentBubble text={it.text} mid={"hark"} name={`Hark 回复 · 经 ${ctx.name(it.turn.relay?.via || it.turn.machine_id)}`} at={it.at} first={first} live={false} raw={ctx.raw} kind="hark" files={ctx.files} />;
    case "blocks":
      return (
        <AgentShell who={"ag:" + it.mid} mid={it.mid} name={ctx.name(it.mid)} at={it.at} first={first} copy={it.text || JSON.stringify(it.blocks)}>
          {it.text ? <div className="mb-2 w-fit max-w-full rounded-2xl rounded-tl-md border border-line bg-panel px-3.5 py-2 text-body-lg shadow-xs"><Markdown text={it.text} raw={ctx.raw} files={ctx.files} /></div> : null}
          <div className="flex flex-col gap-2"><CardList blocks={it.blocks} ctx={{ files: ctx.files, raw: ctx.raw }} /></div>
        </AgentShell>
      );
    case "files":
      return <AgentShell who={"ag:" + it.mid} mid={it.mid} name={ctx.name(it.mid)} at={it.at} first={first} copy={it.files.map((f) => f.name).join("\n")}><Attachments files={it.files} /></AgentShell>;
    case "decision":
      return <DecisionSlot it={it} ctx={ctx} />;
    case "child": return <ChildCard it={it} ctx={ctx} depth={depth} />;
    case "event":
      return <EventRow tone={it.tone} text={it.text} at={it.at} />;
    case "error":
      return (
        <div role="alert" className="msg-in my-2 ml-9.5 flex gap-2.5 rounded-xl border border-bad/30 bg-bad-soft px-3.5 py-3 text-body">
          <AlertTriangle className="mt-0.5 size-4 shrink-0 text-bad" /><div className="min-w-0"><div className="font-semibold text-bad">执行端报错 · {clock(it.at)}</div><pre className="mt-1 font-mono text-body-sm whitespace-pre-wrap break-words">{it.text}</pre></div>
        </div>
      );
    case "result":
      if (it.title === "结果" || it.tone === "ok") return null;
      return (
        <div className={cn("msg-in my-2 ml-9.5 flex gap-2.5 rounded-xl border px-3.5 py-3 text-body", it.tone === "bad" ? "border-bad/30 bg-bad-soft" : "border-ok/30 bg-ok-soft")}>
          {it.tone === "bad" ? <AlertTriangle className="mt-0.5 size-4 shrink-0 text-bad" /> : <Check className="mt-0.5 size-4 shrink-0 text-ok" />}
          <div className="min-w-0 flex-1 break-words">
            <div className="font-semibold">{it.title}</div>
            <Markdown text={it.text} raw={ctx.raw} files={ctx.files} />
          </div>
        </div>
      );
    case "queued": {
      const isLive = !!ctx.passthrough?.(it.mid || it.turn?.machine_id || "");
      if (isLive) return null;
      return (
        <div className="msg-in my-2 ml-9.5 flex gap-2.5 rounded-xl border border-accent-line bg-accent-soft px-3.5 py-3 text-body">
          <Clock className="mt-0.5 size-4 shrink-0 text-accent-ink anim-pulse" />
          {it.turn.queue_ack
            ? <div><div className="font-semibold">{ctx.name(it.mid)} 正在处理前一条消息</div><div className="text-muted">已在排队中，无需重发。</div></div>
            : <div><div className="font-semibold">正在调度 · 等待 {ctx.name(it.mid)} 键入</div><div className="text-muted">已转交自动化守护服务，秒级调度输入。</div></div>}
        </div>
      );
    }
    case "handoff":
      return <HandoffCard it={it} ctx={ctx} />;
    case "typing":
      return (
        <div className={cn("flex gap-2.5", first ? "mt-4" : "mt-1")}>
          <div className="w-7 shrink-0">{first ? <Avatar id={it.mid} name={ctx.name(it.mid)} size="sm" /> : null}</div>
          <div className="rounded-2xl rounded-tl-md border border-line bg-panel px-3.5 py-2.5 shadow-xs"><span className="typing" role="status" aria-label={ctx.name(it.mid) + " 正在处理"}><i /><i /><i /></span></div>
        </div>
      );
    default:
      return (
        <div className="msg-in my-2 ml-9.5 flex gap-2.5 rounded-xl border border-warn/30 bg-warn-soft px-3.5 py-3 text-body">
          <Ban className="mt-0.5 size-4 shrink-0 text-warn" /><div><span className="font-semibold">已请求取消</span>：已停止。</div>
        </div>
      );
  }
});

/** 每条是否为「同一发送者连续发言」的第一条（头像只在第一条出现）。ItemList 与长会话虚拟列表共用。 */
export function firstFlags(items: Item[], ctx: Ctx): boolean[] {
  let prev = "";
  return items.map((it) => {
    const s = sender(it, ctx);
    const first = !!s && s !== prev;
    if (s) prev = s;
    else if (it.t !== "event") prev = "";
    return first || !s;
  });
}

export function ItemList({ items, ctx, depth = 0, rowKey }: { items: Item[]; ctx: Ctx; depth?: number; rowKey?: (it: Item) => string }) {
  const flags = firstFlags(items, ctx);
  return (
    <>
      {items.map((it, i) => rowKey ? (
        // 双渲染修复：非虚拟列表的行包一层 data-row-key，供滚动锚点定位
        // （虚拟路径的 data-row-key 在 ThreadView 的虚拟行包装 div 上）。
        // 包裹 div 无边框无内边距，相邻行的外边距照常穿透合并，视觉无变化。
        <div key={it.k} data-row-key={rowKey(it)}>
          <ItemView it={it} first={flags[i] ?? true} ctx={ctx} depth={depth} />
        </div>
      ) : (
        <ItemView key={it.k} it={it} first={flags[i] ?? true} ctx={ctx} depth={depth} />
      ))}
    </>
  );
}
