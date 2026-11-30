// PDF 分页预览：pdf.js 单独懒加载（不进首包）；只渲染当前页，大 PDF 也不卡；损坏文件给出下载入口。
import { cn } from "@/lib/util";
import { useEffect, useRef, useState } from "react";
import { ChevronLeft, ChevronRight, FileWarning, Minus, Plus } from "lucide-react";
import { fileUrl } from "@/lib/api";
import type { FileMeta } from "@/lib/types";
import { Empty, Spinner } from "@/components/ui/misc";
import { IconBtn } from "@/components/ui/button";
import workerUrl from "pdfjs-dist/build/pdf.worker.min.mjs?url";
import { inputCls } from "@/components/ui/input";

type Doc = { numPages: number; getPage: (n: number) => Promise<Page>; destroy: () => Promise<void> };
type Page = { getViewport: (o: { scale: number }) => { width: number; height: number }; render: (o: { canvas: HTMLCanvasElement; canvasContext: CanvasRenderingContext2D; viewport: unknown }) => { promise: Promise<void>; cancel: () => void } };

export async function openPdf(url: string): Promise<Doc> {
  const pdfjs = await import("pdfjs-dist");
  pdfjs.GlobalWorkerOptions.workerSrc = workerUrl;
  const r = await fetch(url, { credentials: "same-origin" });
  if (!r.ok) throw new Error("HTTP " + r.status);
  const data = new Uint8Array(await r.arrayBuffer());
  return (await pdfjs.getDocument({ data }).promise) as unknown as Doc;
}

export default function PdfView({ f }: { f: FileMeta }) {
  const [doc, setDoc] = useState<Doc | null>(null);
  const [err, setErr] = useState("");
  const [page, setPage] = useState(1);
  const [scale, setScale] = useState(1);
  const [busy, setBusy] = useState(false);
  const canvas = useRef<HTMLCanvasElement>(null);
  const box = useRef<HTMLDivElement>(null);
  useEffect(() => {
    let live = true;
    let d: Doc | null = null;
    setDoc(null); setErr(""); setPage(1);
    openPdf(fileUrl(f.id)).then((x) => { d = x; if (live) setDoc(x); else void x.destroy(); }, (e: Error) => { if (live) setErr(e.message || "无法解析"); });
    return () => { live = false; void d?.destroy(); };
  }, [f.id]);
  useEffect(() => {
    if (!doc || !canvas.current) return;
    let task: { cancel: () => void } | null = null;
    let live = true;
    setBusy(true);
    void doc.getPage(page).then((pg) => {
      if (!live || !canvas.current) return;
      const fit = Math.max(200, (box.current?.clientWidth ?? 600) - 32);
      const base = pg.getViewport({ scale: 1 });
      const vp = pg.getViewport({ scale: (fit / base.width) * scale * (window.devicePixelRatio || 1) });
      const c = canvas.current;
      c.width = vp.width; c.height = vp.height;
      c.style.width = vp.width / (window.devicePixelRatio || 1) + "px";
      const ctx = c.getContext("2d");
      if (!ctx) return;
      const t = pg.render({ canvas: c, canvasContext: ctx, viewport: vp });
      task = t;
      return t.promise;
    }).catch(() => undefined).finally(() => { if (live) setBusy(false); });
    return () => { live = false; task?.cancel(); };
  }, [doc, page, scale]);
  if (err) return <Empty icon={<FileWarning />} title="PDF 无法打开" sub={`文件可能已损坏（${err}），可以下载原文件查看。`} />;
  if (!doc) return <div className="flex h-full items-center justify-center"><Spinner /></div>;
  return (
    <div className="flex h-full flex-col">
      <div ref={box} className="scroll-thin relative min-h-0 flex-1 overflow-auto bg-panel-2 p-4">
        <canvas ref={canvas} className="mx-auto block bg-white shadow-card" aria-label={`第 ${page} 页`} />
        {busy ? <div className="absolute top-3 right-3"><Spinner /></div> : null}
      </div>
      <div className="flex items-center justify-center gap-1 border-t border-line py-1.5 text-body-sm">
        <IconBtn s="iconSm" label="上一页" disabled={page <= 1} onClick={() => setPage(page - 1)}><ChevronLeft /></IconBtn>
        <label className="flex items-center gap-1 text-muted">第
          <input type="number" min={1} max={doc.numPages} value={page} aria-label="页码" onChange={(e) => { const v = Number(e.target.value); if (v >= 1 && v <= doc.numPages) setPage(v); }}
            className={cn(inputCls({ s: "sm" }), "tnum w-12 px-1 text-center")} />/ {doc.numPages} 页</label>
        <IconBtn s="iconSm" label="下一页" disabled={page >= doc.numPages} onClick={() => setPage(page + 1)}><ChevronRight /></IconBtn>
        <span className="mx-1 h-4 w-px bg-line" />
        <IconBtn s="iconSm" label="缩小" onClick={() => setScale(Math.max(0.5, scale / 1.2))}><Minus /></IconBtn>
        <span className="tnum w-11 text-center text-muted">{Math.round(scale * 100)}%</span>
        <IconBtn s="iconSm" label="放大" onClick={() => setScale(Math.min(4, scale * 1.2))}><Plus /></IconBtn>
      </div>
    </div>
  );
}
