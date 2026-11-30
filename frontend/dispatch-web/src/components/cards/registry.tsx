// 结构化卡片：按 block.type 注册渲染器（借鉴 Hark display_blocks）。字段缺失不报错；未知 type 安全降级为可折叠的原始 JSON。
import { useEffect, useState, type ReactNode } from "react";
import { AlertTriangle, Brain, CheckCircle2, ChevronDown, ChevronRight, CircleDashed, CircleSlash, ExternalLink, Info, Loader2, ShieldCheck, Wrench, XCircle } from "lucide-react";
import type { CardBlock } from "@/lib/thread";
import type { FileMeta } from "@/lib/types";
import { cn, str } from "@/lib/util";
import { CodeBlock, Markdown } from "@/components/md/Markdown";
import { Attachments } from "./files";

export interface CardCtx { files: Map<string, FileMeta>; raw: boolean }
type Renderer = (b: CardBlock, ctx: CardCtx) => ReactNode;

const safeUrl = (u: unknown) => (/^https?:\/\//i.test(str(u)) ? str(u) : "");
const Shell = ({ title, children, className, right }: { title?: string; children: ReactNode; className?: string; right?: ReactNode }) => (
  <section className={cn("overflow-hidden rounded-xl border border-line bg-panel shadow-card", className)}>
    {title ? <header className="flex items-center gap-2 border-b border-line px-3 py-2 text-body font-semibold"><span className="min-w-0 flex-1 truncate">{title}</span>{right}</header> : null}
    <div className="p-3">{children}</div>
  </section>
);

function rowsOf(b: CardBlock): { cols: string[]; rows: unknown[][] } {
  const rows = Array.isArray(b.rows) ? (b.rows as unknown[]).slice(0, 200) : [];
  let cols = Array.isArray(b.columns) ? (b.columns as unknown[]).map(str) : [];
  if (rows.length && rows[0] && typeof rows[0] === "object" && !Array.isArray(rows[0])) {
    if (!cols.length) cols = Object.keys(rows[0] as object);
    return { cols, rows: rows.map((r) => cols.map((c) => (r as Record<string, unknown>)?.[c])) };
  }
  return { cols, rows: rows.map((r) => (Array.isArray(r) ? r : [r])) };
}
const cell = (v: unknown) => (v == null ? "" : typeof v === "object" ? JSON.stringify(v) : String(v));

function Summary({ b }: { b: CardBlock }) {
  const md = str(b.markdown) || str(b.text);
  const long = md.length > 600 || md.split("\n").length > 12;
  const [open, setOpen] = useState(!long);
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-panel shadow-card">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="tap flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-hover">
        {open ? <ChevronDown className="size-4 text-muted" /> : <ChevronRight className="size-4 text-muted" />}
        <span className="min-w-0 flex-1"><span className="block truncate text-body font-semibold">{str(b.title) || "摘要"}</span>
          {str(b.subtitle) ? <span className="block truncate text-body-sm text-muted">{str(b.subtitle)}</span> : null}</span>
        <span className="text-body-sm text-muted">{open ? "收起" : "展开"}</span>
      </button>
      {open ? <div className="border-t border-line p-3"><Markdown text={md} /></div> : null}
    </section>
  );
}

function Unknown({ b }: { b: CardBlock }) {
  const [open, setOpen] = useState(false);
  return (
    <section className="rounded-xl border border-dashed border-line-2 bg-panel-2 text-body-sm">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="tap flex w-full items-center gap-2 px-3 py-2 text-left text-muted">
        <Info className="size-4" /><span className="flex-1">这张卡片的类型「{str(b.type) || "?"}」当前版本还不认识{str(b.title) ? `：${str(b.title)}` : ""}</span>
        <span>{open ? "收起" : "看原始数据"}</span>
      </button>
      {open ? <pre className="scroll-thin max-h-72 overflow-auto border-t border-line p-3 font-mono text-body-sm whitespace-pre-wrap">{JSON.stringify(b, null, 2)}</pre> : null}
    </section>
  );
}

const STEP: Record<string, { i: ReactNode; c: string; t: string }> = {
  done: { i: <CheckCircle2 />, c: "text-ok", t: "完成" }, running: { i: <Loader2 className="animate-spin" />, c: "text-run", t: "进行中" },
  failed: { i: <XCircle />, c: "text-bad", t: "失败" }, skipped: { i: <CircleSlash />, c: "text-faint", t: "跳过" }, todo: { i: <CircleDashed />, c: "text-faint", t: "待办" },
};
const TONE: Record<string, { c: string; i: ReactNode }> = {
  ok: { c: "border-ok/30 bg-ok-soft text-ok", i: <CheckCircle2 /> }, warn: { c: "border-warn/30 bg-warn-soft text-warn", i: <AlertTriangle /> },
  bad: { c: "border-bad/30 bg-bad-soft text-bad", i: <XCircle /> }, info: { c: "border-run/30 bg-run-soft text-run", i: <Info /> },
};
const kvList = (v: unknown) => (Array.isArray(v) ? (v as Record<string, unknown>[]).map((x) => ({ label: str(x?.label), value: cell(x?.value) })) : []);

/** 进行中微光文字（AI Elements Shimmer）：灰阶渐变扫过文字本身。 */
export const Shimmer = ({ children }: { children: ReactNode }) => <span className="shimmer-text">{children}</span>;

const TOOLSTEP: Record<string, { i: ReactNode; c: string; t: string }> = {
  done: { i: <CheckCircle2 />, c: "text-ok", t: "完成" }, running: { i: <Loader2 className="animate-spin" />, c: "text-run", t: "进行中" },
  failed: { i: <XCircle />, c: "text-bad", t: "失败" }, pending: { i: <CircleDashed />, c: "text-faint", t: "待执行" },
};
const toolStatus = (b: CardBlock) => str(b.status) || (b.error ? "failed" : "done");
const durText = (b: CardBlock) => (typeof b.duration_ms === "number" ? `${(b.duration_ms / 1000).toFixed(1)}s` : str(b.duration));

function ToolBody({ b }: { b: CardBlock }) {
  const input = b.input ?? b.args ?? b.params;
  const output = b.output ?? b.result;
  return (
    <div className="space-y-2.5">
      {input != null ? (
        <div><div className="mb-1 text-caption font-medium text-faint">输入</div>
          {typeof input === "object" ? <CodeBlock code={JSON.stringify(input, null, 2)} lang="json" /> : <CodeBlock code={str(input)} />}</div>
      ) : null}
      {b.error ? <div className="rounded-lg border border-bad/30 bg-bad-soft px-3 py-2 text-body text-bad-ink">{str(b.error)}</div> : null}
      {output != null ? (
        <div><div className="mb-1 text-caption font-medium text-faint">输出</div>
          {typeof output === "object" ? <CodeBlock code={JSON.stringify(output, null, 2)} lang="json" /> : <Markdown text={str(output)} />}</div>
      ) : null}
      {input == null && output == null && !b.error ? <div className="text-body-sm text-muted">无输入输出记录</div> : null}
    </div>
  );
}

/** 工具调用卡（AI Elements Tool）：状态徽标 + 耗时，输入/输出折叠；同名连续调用由 CardList 合并到这里以 ×N 呈现。 */
export function ToolBlocks({ list }: { list: CardBlock[] }) {
  const [open, setOpen] = useState(false);
  const first = list[0] as CardBlock;
  const name = str(first.name) || str(first.title) || "工具调用";
  const worst = list.some((b) => toolStatus(b) === "failed") ? "failed" : list.some((b) => toolStatus(b) === "running") ? "running" : toolStatus(first);
  const st = TOOLSTEP[worst] ?? (TOOLSTEP.done as { i: ReactNode; c: string; t: string });
  const dur = durText(first);
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-panel shadow-card">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="tap flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-hover">
        <Wrench className="size-4 shrink-0 text-muted" />
        <span className="min-w-0 flex-1 truncate font-mono text-body font-medium">{name}</span>
        {list.length > 1 ? <span className="rounded-full bg-panel-2 px-1.5 py-0.5 text-caption font-semibold text-muted">×{list.length}</span> : null}
        {dur ? <span className="tnum text-body-sm text-faint">{dur}</span> : null}
        <span className={cn("inline-flex items-center gap-1 text-body-sm [&_svg]:size-3.5", st.c)} role="img" aria-label={st.t}>{st.i}{st.t}</span>
        {open ? <ChevronDown className="size-4 shrink-0 text-muted" /> : <ChevronRight className="size-4 shrink-0 text-muted" />}
      </button>
      {open ? (
        <div className="border-t border-line p-3">
          {list.length === 1 ? <ToolBody b={first} /> : (
            <div className="space-y-3">{list.map((b, i) => (
              <div key={i} className={i ? "border-t border-line pt-3" : undefined}>
                <div className="mb-1.5 text-caption font-medium text-faint">第 {i + 1} 次 · {(TOOLSTEP[toolStatus(b)] ?? (TOOLSTEP.done as { i: ReactNode; c: string; t: string })).t}{durText(b) ? ` · ${durText(b)}` : ""}</div>
                <ToolBody b={b} />
              </div>
            ))}</div>
          )}
        </div>
      ) : null}
    </section>
  );
}

/** 推理卡（AI Elements Reasoning）：进行中自动展开并微光，结束可折叠，标题带已思考时长。 */
export function Reasoning({ b }: { b: CardBlock }) {
  const running = str(b.status) === "running";
  const [open, setOpen] = useState(running);
  useEffect(() => { if (running) setOpen(true); }, [running]);
  const secs = typeof b.duration_ms === "number" ? Math.max(0.1, Math.round(b.duration_ms / 100) / 10) : null;
  return (
    <section className="overflow-hidden rounded-xl border border-line bg-panel-2/60">
      <button type="button" onClick={() => setOpen(!open)} aria-expanded={open} className="tap flex w-full items-center gap-2 px-3 py-2 text-left hover:bg-hover">
        <Brain className="size-4 shrink-0 text-muted" />
        <span className="min-w-0 flex-1 truncate text-body font-medium text-fg-2">
          {running ? <Shimmer>思考中…</Shimmer> : <>推理过程{secs ? <span className="tnum text-muted"> · 已思考 {secs} 秒</span> : null}</>}
        </span>
        {open ? <ChevronDown className="size-4 shrink-0 text-muted" /> : <ChevronRight className="size-4 shrink-0 text-muted" />}
      </button>
      {open ? <div className="border-t border-line px-3 py-2.5 text-muted"><Markdown text={str(b.text) || str(b.markdown)} /></div> : null}
    </section>
  );
}

export const RENDERERS: Record<string, Renderer> = {
  text: (b, c) => <Markdown text={str(b.text) || str(b.markdown)} raw={c.raw} />,
  link: (b) => {
    const url = safeUrl(b.url);
    const thumb = safeUrl(b.thumbnail);
    const body = (
      <>
        {thumb ? <img src={thumb} alt="" loading="lazy" className="size-14 shrink-0 rounded-lg border border-line object-cover" /> : null}
        <span className="min-w-0 flex-1">
          <span className="flex items-center gap-1.5">{str(b.role) ? <span className="rounded bg-panel-2 px-1.5 text-caption text-muted">{str(b.role)}</span> : null}
            <span className="truncate text-[13.5px] font-semibold">{str(b.title) || url || "链接"}</span></span>
          {str(b.description) ? <span className="line-clamp-2 block text-body-sm text-muted">{str(b.description)}</span> : null}
          {url ? <span className="block truncate text-body-sm text-accent-ink">{url.replace(/^https?:\/\//, "")}</span> : null}
        </span>
        {url ? <ExternalLink className="size-4 shrink-0 text-faint" /> : null}
      </>
    );
    return url
      ? <a href={url} target="_blank" rel="noopener noreferrer" className="flex max-w-lg items-center gap-3 rounded-xl border border-line bg-panel p-3 shadow-card hover:bg-hover">{body}</a>
      : <div className="flex max-w-lg items-center gap-3 rounded-xl border border-line bg-panel p-3">{body}</div>;
  },
  table: (b) => {
    const { cols, rows } = rowsOf(b);
    return (
      <Shell title={str(b.title) || undefined} right={<span className="text-body-sm font-normal text-muted">{rows.length} 行</span>}>
        <div className="scroll-thin -m-3 max-h-[420px] overflow-auto">
          <table className="w-full border-collapse text-body">
            {cols.length ? <thead className="sticky top-0 bg-panel-2"><tr>{cols.map((c, i) => <th key={i} className="border-b border-line px-3 py-1.5 text-left font-semibold whitespace-nowrap">{c}</th>)}</tr></thead> : null}
            <tbody>{rows.map((r, i) => <tr key={i} className="odd:bg-panel even:bg-panel-2/50">{r.map((v, j) => <td key={j} className="border-b border-line px-3 py-1.5 align-top">{cell(v)}</td>)}</tr>)}</tbody>
          </table>
        </div>
        {str(b.note) ? <div className="mt-3 text-body-sm text-muted">{str(b.note)}</div> : null}
      </Shell>
    );
  },
  summary: (b) => <Summary b={b} />,
  code: (b) => <CodeBlock code={str(b.code)} lang={str(b.lang)} title={str(b.title) || undefined} />,
  file: (b, c) => {
    const f = c.files.get(str(b.file_id)) ?? { id: str(b.file_id), turn_id: "", name: str(b.name) || "附件", size: 0, mime: "", kind: "binary" };
    return <Attachments files={[{ ...f, caption: str(b.caption) || f.caption }]} />;
  },
  image: (b, c) => {
    const f = c.files.get(str(b.file_id)) ?? { id: str(b.file_id), turn_id: "", name: str(b.name) || "图片", size: 0, mime: "image/png", kind: "image" };
    return <Attachments files={[{ ...f, caption: str(b.caption) || f.caption }]} />;
  },
  progress: (b) => {
    const steps = Array.isArray(b.steps) ? (b.steps as Record<string, unknown>[]) : [];
    const done = steps.filter((s) => s?.status === "done").length;
    return (
      <Shell title={str(b.title) || "进度"} right={<span className="tnum text-body-sm font-normal text-muted">{done}/{steps.length}</span>}>
        <div className="mb-2 h-1.5 overflow-hidden rounded-full bg-panel-2"><div className="h-full rounded-full bg-ok transition-all" style={{ width: `${steps.length ? (done / steps.length) * 100 : 0}%` }} /></div>
        <ol className="space-y-1.5">
          {steps.map((s, i) => {
            const st = STEP[str(s?.status)] ?? (STEP.todo as { i: ReactNode; c: string; t: string });
            return (
              <li key={i} className="flex items-start gap-2 text-body">
                <span className={cn("mt-0.5 [&_svg]:size-4", st.c)} role="img" aria-label={st.t}>{st.i}</span>
                <span className="min-w-0 flex-1"><span className={cn(s?.status === "skipped" && "text-faint line-through")}>{str(s?.label)}</span>
                  {str(s?.detail) ? <span className="block text-body-sm text-muted">{str(s?.detail)}</span> : null}</span>
              </li>
            );
          })}
        </ol>
      </Shell>
    );
  },
  approval: (b) => (
    <Shell title={str(b.title) || "待批准"} right={<ShieldCheck className="size-4 text-warn" />}>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-body">
        {kvList(b.fields).map((f, i) => <div key={i} className="contents"><dt className="text-muted">{f.label}</dt><dd className="break-words">{f.value}</dd></div>)}
      </dl>
      {str(b.note) ? <div className="mt-2 text-body-sm text-muted">{str(b.note)}</div> : null}
    </Shell>
  ),
  kv: (b) => (
    <Shell title={str(b.title) || undefined}>
      <dl className="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1 text-body">
        {kvList(b.items).map((f, i) => <div key={i} className="contents"><dt className="text-muted">{f.label}</dt><dd className="break-words">{f.value}</dd></div>)}
      </dl>
    </Shell>
  ),
  callout: (b) => {
    const t = TONE[str(b.tone)] ?? (TONE.info as { c: string; i: ReactNode });
    return (
      <div role="note" className={cn("flex gap-2.5 rounded-xl border p-3 text-body [&>svg]:mt-0.5 [&>svg]:size-4 [&>svg]:shrink-0", t.c)}>
        {t.i}<div className="min-w-0 text-fg">{str(b.title) ? <div className="font-semibold">{str(b.title)}</div> : null}<Markdown text={str(b.text)} /></div>
      </div>
    );
  },
  tool: (b) => <ToolBlocks list={[b]} />,
  reasoning: (b) => <Reasoning b={b} />,
  actions: (b) => {
    const acts = Array.isArray(b.actions) ? (b.actions as { label?: string; text?: string; onClick?: () => void }[]) : [];
    if (!acts.length) return null;
    return (
      <div className="flex flex-wrap gap-2 pt-1">
        {acts.map((act, i) => (
          <button
            key={i}
            type="button"
            onClick={act.onClick}
            className="tap inline-flex items-center gap-1.5 rounded-full border border-line bg-panel px-3.5 py-1.5 text-body-sm font-medium text-fg shadow-xs transition-colors hover:border-accent hover:bg-hover active:scale-95"
          >
            {str(act.label || act.text || "操作")}
          </button>
        ))}
      </div>
    );
  },
};

export function Card({ b, ctx }: { b: CardBlock; ctx: CardCtx }) {
  const r = RENDERERS[str(b.type)];
  return <>{r ? r(b, ctx) : <Unknown b={b} />}</>;
}

/** 块列表渲染：连续同名 tool 块合并成一张 ×N 卡（Setproduct 折叠规则），其余逐块走注册表。 */
export function CardList({ blocks, ctx }: { blocks: CardBlock[]; ctx: CardCtx }) {
  const out: ReactNode[] = [];
  let i = 0;
  while (i < blocks.length) {
    const b = blocks[i] as CardBlock;
    if (str(b?.type) === "tool") {
      const name = str(b.name) || str(b.title);
      let j = i + 1;
      while (j < blocks.length) {
        const nb = blocks[j] as CardBlock;
        if (str(nb?.type) !== "tool" || (str(nb.name) || str(nb.title)) !== name) break;
        j++;
      }
      out.push(<ToolBlocks key={i} list={blocks.slice(i, j)} />);
      i = j;
    } else {
      out.push(<Card key={i} b={b} ctx={ctx} />);
      i++;
    }
  }
  return <>{out}</>;
}
