import { useEffect, useState } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { ArrowUp, Ban, CheckCircle2, Clock, HelpCircle, Send, ShieldAlert } from "lucide-react";
import { decisionStatus, type DecisionPayload } from "@/lib/thread";
import type { DecisionState, ThreadTurn } from "@/lib/types";
import { clock, left, pad } from "@/lib/time";
import { cn } from "@/lib/util";
import { decide } from "@/data/actions";
import { Button } from "@/components/ui/button";
import { Pill } from "@/components/ui/misc";
import { inputCls } from "@/components/ui/input";

export function useNow(ms: number) {
  const [n, setN] = useState(() => Date.now());
  useEffect(() => { const t = setInterval(() => setN(Date.now()), ms); return () => clearInterval(t); }, [ms]);
  return n;
}

const hm = (t: number) => { const d = new Date(t); return `${pad(d.getHours())}:${pad(d.getMinutes())}`; };

export interface DecisionProps { thread: string; turn: ThreadTurn; d: DecisionPayload; state: DecisionState | null; at: string; from: string; reason?: string | null; pinned?: boolean }

/** 原位置的指引行：待答的卡已固定在会话顶部（decfix 同款），这里只留一行「去作答」。 */
export function DecisionRef({ d, onJump }: { d: DecisionPayload; onJump: () => void }) {
  return (
    <div className="msg-in my-2 flex items-center gap-2 rounded-lg border border-accent-line bg-accent-soft/60 px-3 py-2 text-body">
      <HelpCircle className="size-4 shrink-0 text-accent-ink" />
      <span className="min-w-0 flex-1 break-words"><b className="font-semibold text-accent-ink">需要你决定：</b>{d.question}<span className="text-muted">（卡片已固定在会话顶部）</span></span>
      <button type="button" onClick={onJump} className="tap inline-flex h-7 shrink-0 items-center gap-1 rounded-md px-2 text-body-sm font-medium text-accent-ink hover:bg-accent-soft"><ArrowUp className="size-3.5" />去作答</button>
    </div>
  );
}

export function DecisionCard({ thread, turn, d, state, at, from, reason = null, pinned = false }: DecisionProps) {
  const qc = useQueryClient();
  const [busy, setBusy] = useState<string | null>(null);
  const [text, setText] = useState("");
  const now = useNow(15000);
  const ds = decisionStatus(d, state, turn, reason, now);
  const status = ds.status;
  const remain = ds.expires != null ? left(ds.expires, now) : null;
  const approval = d.style === "approval";
  const disabled = status !== "open" || !!busy;
  const send = async (opt: string | null) => {
    if (disabled) return;
    setBusy(opt ?? "text");
    const ok = await decide(qc, thread, turn.id, d.qid, opt, opt ? null : text.trim());
    if (ok) setText("");
    setBusy(null);
  };
  const tag = status === "open" ? (approval ? "需要你批准" : "需要你决定") : status === "answered" ? "已作答" : status === "expired" ? "已过期" : "已关闭";
  return (
    <section role="group" aria-label={`${tag}：${d.question}`} data-decision={d.qid} data-status={status} data-pinned={pinned || undefined}
      className={cn("overflow-hidden rounded-xl border bg-panel", pinned ? "w-full border-2 shadow-pop" : "max-w-xl shadow-card",
        status === "open" ? (approval ? "border-warn/60" : pinned ? "border-accent" : "border-accent-line") : "border-line")}>
      <header className={cn("flex items-start gap-2 px-3.5 pt-3", status !== "open" && "opacity-80")}>
        <span className={cn("mt-0.5 [&_svg]:size-4", approval ? "text-warn" : "text-accent-ink")}>{approval ? <ShieldAlert /> : <HelpCircle />}</span>
        <div className="min-w-0 flex-1">
          <div className="text-body-lg font-semibold break-words">{d.question}</div>
          <div className="mt-0.5 flex flex-wrap items-center gap-1.5 text-body-sm text-muted">
            <span>{from}</span><span>·</span><time>{clock(at)}</time>
            {status === "open" && remain && ds.expires != null ? <span className="inline-flex items-center gap-1 font-medium text-warn"><Clock className="size-3" />{hm(ds.expires)} 前有效（还剩 {remain}）</span> : null}
            {status === "answered" ? <Pill tone="done">已作答</Pill> : null}
            {status === "expired" ? <Pill tone="warn">已过期</Pill> : null}{status === "closed" ? <Pill tone="closed">已关闭</Pill> : null}
          </div>
        </div>
      </header>
      {approval && d.fields.length ? (
        <dl className="mx-3.5 mt-2 grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 rounded-lg bg-panel-2 p-2.5 text-body">
          {d.fields.map((f, i) => <div key={i} className="contents"><dt className="text-muted">{f.label}</dt><dd className="font-medium break-words">{f.value}</dd></div>)}
        </dl>
      ) : null}
      <div className="flex flex-wrap gap-2 px-3.5 py-3">
        {d.options.map((o) => {
          const picked = status === "answered" && state?.option_id === o.id;
          const primary = approval && /^(ok|yes|approve|y)$/i.test(o.id);
          return (
            <button key={o.id} type="button" disabled={disabled && !picked} aria-pressed={picked} onClick={() => void send(o.id)} title={o.detail || o.label}
              className={cn("tap min-h-9 rounded-lg border px-3 py-1.5 text-left text-body transition-colors disabled:cursor-default",
                picked ? "border-accent bg-accent-soft text-accent-ink" : primary && !disabled ? "border-transparent bg-accent text-accent-fg hover:opacity-90"
                  : "border-line bg-panel enabled:hover:border-accent-line enabled:hover:bg-accent-soft disabled:opacity-50")}>
              <span className="flex items-center gap-1.5 font-medium">{picked ? <CheckCircle2 className="size-4" /> : null}{busy === o.id ? "提交中…" : o.label}</span>
              {o.detail ? <span className="block text-body-sm font-normal opacity-75">{o.detail}</span> : null}
            </button>
          );
        })}
      </div>
      {d.allow_text && status === "open" ? (
        <form onSubmit={(e) => { e.preventDefault(); if (text.trim()) void send(null); }} className="flex gap-2 border-t border-line px-3.5 py-2.5">
          <input value={text} onChange={(e) => setText(e.target.value)} disabled={disabled} placeholder="或者直接写你的决定…" aria-label="自由输入你的决定" maxLength={2000}
            className={cn(inputCls(), "h-9 flex-1")} />
          <Button type="submit" v="primary" disabled={disabled || !text.trim()} aria-label="提交自由输入"><Send />{busy === "text" ? "提交中" : "提交"}</Button>
        </form>
      ) : null}
      {status === "answered" ? (
        <div className="flex items-center gap-1.5 border-t border-line bg-panel-2 px-3.5 py-2 text-body-sm text-muted">
          <CheckCircle2 className="size-4 text-ok" />
          <span className="min-w-0 flex-1">已答：{state?.label || state?.text || state?.option_id}{state?.follow_up_turn_id ? " · 已让机器继续" : ""}</span>
        </div>
      ) : status === "closed" ? (
        <div className="flex items-center gap-1.5 border-t border-line bg-panel-2 px-3.5 py-2 text-body-sm font-semibold text-warn" role="note">
          <Ban className="size-4 shrink-0" /><span className="min-w-0 flex-1">已关闭，不能再选：{ds.reason}</span>
        </div>
      ) : status === "expired" ? (
        <div className="flex items-center gap-1.5 border-t border-line bg-panel-2 px-3.5 py-2 text-body-sm font-semibold text-warn" role="note">
          <Clock className="size-4 shrink-0" /><span className="min-w-0 flex-1">已过期{ds.expires != null ? `（${hm(ds.expires)} 截止）` : ""}，不能再选</span>
        </div>
      ) : status === "open" ? (
        <div className="border-t border-line px-3.5 py-2 text-body-sm text-muted">{approval ? "批准前请核对明细；只能答一次" : "点一个选项，机器会按你的选择继续；只能答一次"}</div>
      ) : null}
    </section>
  );
}
