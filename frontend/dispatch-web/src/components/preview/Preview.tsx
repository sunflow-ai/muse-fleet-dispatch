// 右侧预览面板：图片缩放/切换、PDF 分页（pdf.js 懒加载）、代码/Markdown/JSON 高亮；可拖宽、可关；手机全屏抽屉下滑关闭。
import { lazy, Suspense, useEffect, useRef, useState, type PointerEvent as RPE, type TouchEvent } from "react";
import { ChevronLeft, ChevronRight, Download, FileWarning, Maximize2, Minus, Plus, X } from "lucide-react";
import { api, fileUrl } from "@/lib/api";
import type { FileMeta } from "@/lib/types";
import { bytes, cn } from "@/lib/util";
import { langOf } from "@/lib/highlight";
import { useUI } from "@/store/ui";
import { CodeBlock, Markdown } from "@/components/md/Markdown";
import { Empty, Spinner } from "@/components/ui/misc";
import { IconBtn } from "@/components/ui/button";
import { isImage } from "@/components/cards/files";

const PdfView = lazy(() => import("./PdfView"));

export function ImageView({ f }: { f: FileMeta }) {
  const [z, setZ] = useState(1);
  const [p, setP] = useState({ x: 0, y: 0 });
  const [bad, setBad] = useState(false);
  const drag = useRef<{ x: number; y: number; px: number; py: number } | null>(null);
  const pts = useRef(new Map<number, { x: number; y: number }>());
  const pinch = useRef<{ d: number; z: number } | null>(null);
  useEffect(() => { setZ(1); setP({ x: 0, y: 0 }); setBad(false); }, [f.id]);
  const zoom = (v: number) => { const n = Math.min(8, Math.max(0.25, v)); setZ(n); if (n <= 1) setP({ x: 0, y: 0 }); };
  const down = (e: RPE) => {
    pts.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId);
    if (pts.current.size === 2) {
      const [a, b] = [...pts.current.values()] as [{ x: number; y: number }, { x: number; y: number }];
      pinch.current = { d: Math.hypot(a.x - b.x, a.y - b.y), z };
    } else drag.current = { x: e.clientX, y: e.clientY, px: p.x, py: p.y };
  };
  const move = (e: RPE) => {
    if (!pts.current.has(e.pointerId)) return;
    pts.current.set(e.pointerId, { x: e.clientX, y: e.clientY });
    if (pinch.current && pts.current.size === 2) {
      const [a, b] = [...pts.current.values()] as [{ x: number; y: number }, { x: number; y: number }];
      zoom(pinch.current.z * (Math.hypot(a.x - b.x, a.y - b.y) / pinch.current.d));
    } else if (drag.current && z > 1) setP({ x: drag.current.px + e.clientX - drag.current.x, y: drag.current.py + e.clientY - drag.current.y });
  };
  const up = (e: RPE) => { pts.current.delete(e.pointerId); if (pts.current.size < 2) pinch.current = null; if (!pts.current.size) drag.current = null; };
  if (bad) return <Empty icon={<FileWarning />} title="图片无法显示" sub="文件可能已损坏或格式不受支持，可以下载原文件查看。" />;
  return (
    <div className="relative flex h-full flex-col">
      <div className="relative min-h-0 flex-1 touch-none overflow-hidden bg-[repeating-conic-gradient(var(--hover)_0%_25%,transparent_0%_50%)] bg-[length:16px_16px]"
        onWheel={(e) => zoom(z * (e.deltaY < 0 ? 1.12 : 1 / 1.12))} onPointerDown={down} onPointerMove={move} onPointerUp={up} onPointerCancel={up}
        onDoubleClick={() => zoom(z > 1 ? 1 : 2)} style={{ cursor: z > 1 ? "grab" : "zoom-in" }}>
        <img src={fileUrl(f.id)} alt={f.caption || f.name} draggable={false} onError={() => setBad(true)}
          className="absolute inset-0 m-auto max-h-full max-w-full object-contain select-none" style={{ transform: `translate(${p.x}px, ${p.y}px) scale(${z})`, transition: drag.current || pinch.current ? "none" : "transform .12s" }} />
      </div>
      <div className="flex items-center justify-center gap-1 border-t border-line py-1.5">
        <IconBtn s="iconSm" label="缩小" onClick={() => zoom(z / 1.25)}><Minus /></IconBtn>
        <button type="button" className="tap tnum h-7 min-w-14 rounded-md text-body-sm text-muted hover:bg-hover" onClick={() => zoom(1)} aria-label="重置缩放">{Math.round(z * 100)}%</button>
        <IconBtn s="iconSm" label="放大" onClick={() => zoom(z * 1.25)}><Plus /></IconBtn>
        {f.meta?.w ? <span className="ml-2 text-caption text-faint">{f.meta.w}×{f.meta.h}</span> : null}
      </div>
    </div>
  );
}

export function TextView({ f }: { f: FileMeta }) {
  const [s, setS] = useState<{ text?: string; err?: string }>({});
  useEffect(() => {
    const c = new AbortController();
    setS({});
    api.fileText(f.id, c.signal).then((text) => setS({ text }), (e: Error) => { if (e.name !== "AbortError") setS({ err: e.message }); });
    return () => c.abort();
  }, [f.id]);
  if (s.err) return <Empty icon={<FileWarning />} title="读取失败" sub={s.err} />;
  if (s.text == null) return <div className="flex h-full items-center justify-center"><Spinner /></div>;
  const lang = langOf("", f.name);
  let body = s.text;
  if (lang === "json") { try { body = JSON.stringify(JSON.parse(s.text), null, 2); } catch { /* 原样 */ } }
  return (
    <div className="scroll-thin h-full overflow-auto p-3">
      {lang === "markdown" ? <div className="rounded-xl border border-line bg-panel p-4"><Markdown text={body} /></div> : <CodeBlock code={body} lang={lang} name={f.name} />}
    </div>
  );
}

function Body({ f }: { f: FileMeta }) {
  if (isImage(f)) return <ImageView f={f} />;
  if (f.kind === "pdf") return <Suspense fallback={<div className="flex h-full items-center justify-center"><Spinner /></div>}><PdfView f={f} /></Suspense>;
  if (f.kind === "text") return <TextView f={f} />;
  return <Empty icon={<FileWarning />} title="这种文件不能预览" sub={`${f.mime || "未知类型"} · ${bytes(f.size)}，请下载后打开。`} />;
}

export default function Preview({ mobile }: { mobile: boolean }) {
  const p = useUI((s) => s.preview);
  const close = useUI((s) => s.closePreview);
  const step = useUI((s) => s.stepPreview);
  const w = useUI((s) => s.previewW);
  const setW = useUI((s) => s.setPreviewW);
  const [dy, setDy] = useState(0);
  const sy = useRef<number | null>(null);
  const rs = useRef<{ x: number; w: number } | null>(null);
  useEffect(() => {
    if (!p) return;
    const k = (e: KeyboardEvent) => {
      // 预览开着时 ESC 只关预览：capture 阶段先于视口开关处理，并 preventDefault 告诉后面的处理器「这下已经用掉了」
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); close(); return; }
      if (e.key === "ArrowRight" && p.files.length > 1) step(1);
      if (e.key === "ArrowLeft" && p.files.length > 1) step(-1);
    };
    window.addEventListener("keydown", k, true);
    return () => window.removeEventListener("keydown", k, true);
  }, [p, close, step]);
  if (!p) return null;
  const f = p.files[p.index] as FileMeta;
  const n = p.files.length;
  const head = (
    <header className="flex h-12 shrink-0 items-center gap-1 border-b border-line px-2" onTouchStart={(e: TouchEvent) => { sy.current = e.touches[0]?.clientY ?? null; }}
      onTouchMove={(e: TouchEvent) => { if (mobile && sy.current != null && e.touches[0]) setDy(Math.max(0, e.touches[0].clientY - sy.current)); }}
      onTouchEnd={() => { if (dy > 90) close(); setDy(0); sy.current = null; }}>
      {mobile ? <span aria-hidden className="absolute top-1.5 left-1/2 h-1 w-10 -translate-x-1/2 rounded-full bg-line-2" /> : null}
      <div className="min-w-0 flex-1 px-1"><div className="truncate text-body font-medium" title={f.name}>{f.name}</div><div className="text-caption text-muted">{bytes(f.size)}{n > 1 ? ` · ${p.index + 1} / ${n}` : ""}{f.source === "hark" ? " · 来自 Hark" : ""}</div></div>
      {n > 1 ? <><IconBtn s="iconSm" label="上一个（←）" onClick={() => step(-1)}><ChevronLeft /></IconBtn><IconBtn s="iconSm" label="下一个（→）" onClick={() => step(1)}><ChevronRight /></IconBtn></> : null}
      <a href={fileUrl(f.id)} target="_blank" rel="noopener" aria-label="新标签页打开" className="tap inline-flex size-7 items-center justify-center rounded-md text-muted hover:bg-hover"><Maximize2 className="size-4" /></a>
      <a href={fileUrl(f.id, "download=1")} download={f.name} aria-label="下载" className="tap inline-flex size-7 items-center justify-center rounded-md text-muted hover:bg-hover"><Download className="size-4" /></a>
      <IconBtn s="iconSm" label="关闭预览（Esc）" onClick={close}><X /></IconBtn>
    </header>
  );
  const strip = n > 1 ? (
    <div className="scroll-thin flex shrink-0 gap-1.5 overflow-x-auto border-t border-line p-2" aria-label="附件列表">
      {p.files.map((x, i) => (
        <button key={x.id} type="button" onClick={() => useUI.setState({ preview: { ...p, index: i } })} aria-label={`第 ${i + 1} 个：${x.name}`} aria-current={i === p.index}
          className={cn("tap size-12 shrink-0 overflow-hidden rounded-md border text-[10px] text-muted", i === p.index ? "border-accent ring-1 ring-accent" : "border-line")}>
          {isImage(x) ? <img src={fileUrl(x.id)} alt="" loading="lazy" className="size-full object-cover" /> : <span className="flex size-full items-center justify-center bg-panel-2 px-0.5 break-all">{x.name.split(".").pop()}</span>}
        </button>
      ))}
    </div>
  ) : null;
  if (mobile) {
    return (
      <div className="fixed inset-0 z-40 flex flex-col bg-panel safe-t" role="dialog" aria-modal="true" aria-label={"预览 " + f.name}
        style={{ transform: dy ? `translateY(${dy}px)` : undefined, transition: dy ? "none" : "transform .2s" }}>
        {head}<div className="min-h-0 flex-1"><Body f={f} /></div>{strip}<div className="safe-b" />
      </div>
    );
  }
  return (
    <aside className="relative flex h-full shrink-0 flex-col border-l border-line bg-panel" style={{ width: w }} aria-label={"预览 " + f.name}>
      <div role="separator" aria-orientation="vertical" aria-label="拖动调整预览宽度" tabIndex={0}
        onKeyDown={(e) => { if (e.key === "ArrowLeft") setW(w + 24); if (e.key === "ArrowRight") setW(w - 24); }}
        onPointerDown={(e) => { rs.current = { x: e.clientX, w }; (e.currentTarget as HTMLElement).setPointerCapture?.(e.pointerId); }}
        onPointerMove={(e) => { if (rs.current) setW(rs.current.w + rs.current.x - e.clientX); }}
        onPointerUp={() => { rs.current = null; }}
        className="absolute inset-y-0 -left-1 z-10 w-2 cursor-col-resize hover:bg-accent/30 focus-visible:bg-accent/40" />
      {head}<div className="min-h-0 flex-1"><Body f={f} /></div>{strip}
    </aside>
  );
}
