import { isValidElement, memo, useEffect, useMemo, useRef, useState, type ComponentProps, type ReactNode } from "react";
import { Check, ChevronDown, Copy } from "lucide-react";
import { toast } from "sonner";
import { Streamdown, type Components } from "streamdown";
import { logLike } from "@/lib/md";
import { copyText } from "@/lib/copy";
import { highlight, langOf } from "@/lib/highlight";
import { cn } from "@/lib/util";
import { fileUrl } from "@/lib/api";
import type { FileMeta } from "@/lib/types";
import { useUI } from "@/store/ui";

function codeText(children: ReactNode): string {
  if (typeof children === "string") return children;
  if (Array.isArray(children)) return children.map(codeText).join("");
  return "";
}

/** Streamdown 的代码块落点：拆出语言与源码，交给自有 CodeBlock（折叠/复制/高亮管线不变）。 */
function SdPre({ children, node: _node, ...rest }: ComponentProps<"pre"> & { node?: unknown }) {
  const child = Array.isArray(children) ? children[0] : children;
  if (isValidElement(child)) {
    const p = child.props as { className?: string; children?: ReactNode };
    const code = codeText(p.children);
    if (code) {
      const lang = /language-([\w-]+)/.exec(p.className ?? "")?.[1];
      return <CodeBlock code={code.replace(/\n$/, "")} lang={lang} />;
    }
  }
  return <pre {...rest}>{children}</pre>;
}

/** Markdown 里的图片：站内附件走灯箱大图（与附件缩略图同一预览），外链图点开新标签页看原图。 */
function MdImg({ src, alt, files }: { src: string; alt: string; files?: Map<string, FileMeta> }) {
  const open = useUI((s) => s.openPreview);
  const m = /f_[0-9a-f]{16}/.exec(src);
  const f = m ? files?.get(m[0]) : undefined;
  if (f) {
    const list = [...(files?.values() ?? [])].filter((x) => x.kind === "image");
    const idx = Math.max(0, list.findIndex((x) => x.id === f.id));
    return (
      <img src={fileUrl(f.id)} alt={alt || f.name} loading="lazy" onClick={() => open(list, idx)}
        className="my-1 max-h-72 max-w-full cursor-zoom-in rounded-lg border border-line object-contain" />
    );
  }
  return (
    <a href={src} target="_blank" rel="noopener noreferrer" className="block w-fit" aria-label={`打开图片${alt ? "：" + alt : ""}`}>
      <img src={src} alt={alt} loading="lazy" className="my-1 max-h-72 max-w-full cursor-zoom-in rounded-lg border border-line object-contain" />
    </a>
  );
}

const FOLD = 24;
export const CodeBlock = memo(function CodeBlock({ code, lang, title, open, name }: { code: string; lang?: string; title?: string; open?: boolean; name?: string }) {
  const lines = useMemo(() => code.split("\n").length, [code]);
  const [all, setAll] = useState(lines <= FOLD + 6);
  const [html, setHtml] = useState<string | null>(null);
  const [done, setDone] = useState(false);
  const copyTimer = useRef<ReturnType<typeof setTimeout> | undefined>(undefined);
  useEffect(() => () => clearTimeout(copyTimer.current), []);
  const l = langOf(lang ?? "", name);
  const shown = all ? code : code.split("\n").slice(0, FOLD).join("\n");
  useEffect(() => {
    let live = true;
    highlight(shown, l).then((h) => { if (live) setHtml(h); }, () => undefined);
    return () => { live = false; };
  }, [shown, l]);
  const copy = async () => {
    const how = await copyText(code, "代码");
    if (how !== "manual") {
      toast.success("已复制代码");
      setDone(true);
      clearTimeout(copyTimer.current);
      copyTimer.current = setTimeout(() => setDone(false), 1500);
    }
  };
  return (
    <div className="not-prose my-1 overflow-hidden rounded-lg border border-line bg-code">
      <div className="flex h-8 items-center gap-2 border-b border-line px-2.5 text-[12px] text-muted">
        <span className="min-w-0 flex-1 truncate font-mono">{title ? title + " · " : ""}{lang || "代码"}{open ? " · 输出中…" : ""}<span className="ml-2 text-faint">{lines} 行</span></span>
        <button type="button" onClick={copy} aria-label="复制这段代码" className="tap inline-flex h-6 items-center gap-1 rounded-md px-1.5 hover:bg-hover hover:text-fg">
          {done ? <Check className="size-3.5 text-ok" /> : <Copy className="size-3.5" />}<span>{done ? "已复制" : "复制"}</span>
        </button>
      </div>
      <pre className="scroll-thin max-h-[480px] overflow-auto p-3 font-mono text-[12.5px] leading-[1.55]">
        {html != null ? <code dangerouslySetInnerHTML={{ __html: html }} /> : <code>{shown}</code>}
      </pre>
      {!all ? (
        <button type="button" onClick={() => setAll(true)} className="tap flex h-8 w-full items-center justify-center gap-1 border-t border-line text-[12px] text-muted hover:bg-hover">
          <ChevronDown className="size-3.5" />展开全部 {lines} 行
        </button>
      ) : null}
    </div>
  );
});

const MONO_SKIP = /[*`_~[\]]/;
/** 对齐日志段（旧解析器的 logLike 规则）：无行内标记的纯文本段整段等宽渲染，保住列对齐。 */
const isMonoPara = (b: string) => {
  const lines = b.split("\n");
  return logLike(lines) && !MONO_SKIP.test(b) && !lines.some((l) => /^\s*(#|>|[-+*]\s|\d+[.)]\s|```|\|)/.test(l));
};

/** 按空行切段（围栏内不切），只为挑出 mono 段；普通段会重新拼回整段交给 Streamdown，保证流式补全只作用在真正的末段。 */
function splitBlocks(text: string): string[] {
  const out: string[] = [];
  let buf: string[] = [];
  let fence = false;
  for (const line of text.split("\n")) {
    if (/^\s*```/.test(line)) fence = !fence;
    if (!fence && line.trim() === "" && buf.length) { out.push(buf.join("\n")); buf = []; continue; }
    buf.push(line);
  }
  if (buf.length) out.push(buf.join("\n"));
  return out;
}

export const Markdown = memo(function Markdown({ text, raw, className, files, live }: { text: string; raw?: boolean; className?: string; files?: Map<string, FileMeta>; live?: boolean }) {
  const components = useMemo<Components>(() => ({
    img: ({ src, alt }: ComponentProps<"img">) => <MdImg src={typeof src === "string" ? src : ""} alt={alt ?? ""} files={files} />,
    pre: SdPre,
    // 标题降级映射与旧解析器一致（# → h3 起），保住原有字号阶梯，不让消息里出现页面级大标题
    h1: ({ children }: ComponentProps<"h1">) => <h3>{children}</h3>,
    h2: ({ children }: ComponentProps<"h2">) => <h4>{children}</h4>,
    h3: ({ children }: ComponentProps<"h3">) => <h5>{children}</h5>,
    h4: ({ children }: ComponentProps<"h4">) => <h6>{children}</h6>,
    h5: ({ children }: ComponentProps<"h5">) => <h6>{children}</h6>,
    h6: ({ children }: ComponentProps<"h6">) => <h6>{children}</h6>,
  }), [files]);
  const segs = useMemo(() => {
    if (raw) return null;
    const out: { mono?: string; md?: string }[] = [];
    let acc: string[] = [];
    const flush = () => { if (acc.length) { out.push({ md: acc.join("\n\n") }); acc = []; } };
    for (const b of splitBlocks(text)) {
      if (isMonoPara(b)) { flush(); out.push({ mono: b }); } else acc.push(b);
    }
    flush();
    return out;
  }, [text, raw]);
  if (!segs) return <div className={cn("font-mono text-[12.5px] whitespace-pre-wrap break-words", className)}>{text}</div>;
  return (
    <div className={cn("md", className)}>
      {segs.map((s, i) => s.mono != null
        ? <p key={i} className="mono">{s.mono}</p>
        : (
          <Streamdown key={i} mode={live ? "streaming" : "static"} isAnimating={!!live} parseIncompleteMarkdown={!!live} components={components} controls={{ table: false }} linkSafety={{ enabled: false }}>
            {s.md}
          </Streamdown>
        ))}
    </div>
  );
});
