import { useState } from "react";
import { Download, Eye, FileCode2, FileImage, FileText, FileWarning, File as FileIcon } from "lucide-react";
import { fileUrl } from "@/lib/api";
import type { FileMeta } from "@/lib/types";
import { bytes, cn } from "@/lib/util";
import { useUI } from "@/store/ui";
import { Pill } from "@/components/ui/misc";

const imageType = (f: Pick<FileMeta, "kind" | "mime">) => f.kind === "image" || /^image\/(png|jpe?g|gif|webp)$/.test(f.mime ?? "");
/** 服务端从文件头读出的宽高明显不合理（0、超过 30000 px）→ 文件头已损坏，浏览器也解不出来：直接按坏图降级，不去加载。 */
export const brokenImage = (f: Pick<FileMeta, "kind" | "mime" | "meta">) => {
  if (!imageType(f) || !f.meta || (f.meta.w == null && f.meta.h == null)) return false;
  const w = Number(f.meta.w), h = Number(f.meta.h);
  return !(w > 0 && h > 0 && w <= 30000 && h <= 30000);
};
export const isImage = (f: Pick<FileMeta, "kind" | "mime" | "meta">) => imageType(f) && !brokenImage(f);
export const canPreview = (f: FileMeta) => isImage(f) || f.kind === "pdf" || f.kind === "text";
const name = (f: FileMeta) => f.name;

function KindIcon({ f }: { f: FileMeta }) {
  if (brokenImage(f)) return <FileWarning />;
  if (isImage(f)) return <FileImage />;
  if (f.kind === "pdf") return <FileText />;
  if (f.kind === "text") return <FileCode2 />;
  return <FileIcon />;
}

export function FileCard({ f, all }: { f: FileMeta; all: FileMeta[] }) {
  const open = useUI((s) => s.openPreview);
  const pv = canPreview(f);
  const list = all.filter(canPreview);
  return (
    <div className="flex max-w-md items-center gap-3 rounded-xl border border-line bg-panel p-2.5 pr-2 shadow-card">
      <button type="button" disabled={!pv} onClick={() => open(list, list.indexOf(f))} aria-label={`预览 ${name(f)}`}
        className="tap flex size-10 shrink-0 items-center justify-center rounded-lg bg-panel-2 text-muted [&_svg]:size-5 enabled:hover:bg-hover">
        <KindIcon f={f} />
      </button>
      <div className="min-w-0 flex-1">
        <div className="truncate text-body font-medium" title={name(f)}>{name(f)}</div>
        {/* 窄屏（360）时整段换行而不是在「PDF · / 200 页」中间断开：每段不折行，坏图提示独占一行 */}
        <div className="flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-body-sm text-muted">
          {brokenImage(f) ? <span className="basis-full text-warn">图片无法显示（文件可能已损坏）</span> : <><span className="min-w-0 truncate whitespace-nowrap">{f.kind === "pdf" ? `PDF${f.meta?.pages ? ` · ${f.meta.pages} 页` : ""}` : (f.mime || "文件")}</span><span>·</span></>}<span className="tnum whitespace-nowrap">{bytes(f.size)}</span>
          {f.source === "hark" ? <Pill tone="hark">来自 Hark</Pill> : null}
        </div>
        {f.caption ? <div className="truncate text-body-sm text-fg-2">{f.caption}</div> : null}
      </div>
      {pv ? <a role="button" onClick={(e) => { e.preventDefault(); open(list, list.indexOf(f)); }} href={fileUrl(f.id)} aria-label="预览" className="tap inline-flex size-8 items-center justify-center rounded-lg text-muted hover:bg-hover hover:text-fg"><Eye className="size-4" /></a> : null}
      <a href={fileUrl(f.id, "download=1")} download={name(f)} aria-label={`下载 ${name(f)}`} className="tap inline-flex size-8 items-center justify-center rounded-lg text-muted hover:bg-hover hover:text-fg"><Download className="size-4" /></a>
    </div>
  );
}

export function Thumb({ f, onOpen, className, big }: { f: FileMeta; onOpen: () => void; className?: string; big?: boolean }) {
  const [bad, setBad] = useState(false);
  const w = f.meta?.w, h = f.meta?.h;
  return (
    <button type="button" onClick={onOpen} aria-label={`查看图片 ${name(f)}`}
      className={cn("group relative block min-h-11 min-w-11 overflow-hidden rounded-xl border border-line bg-panel-2", className)}>
      {bad ? (
        <span className="flex h-full min-h-28 w-full flex-col items-center justify-center gap-1 p-3 text-body-sm text-muted"><FileWarning className="size-6" />图片无法显示<span className="truncate">{name(f)}</span></span>
      ) : (
        <img src={fileUrl(f.id)} alt={f.caption || name(f)} loading="lazy" decoding="async" width={w} height={h} onError={() => setBad(true)}
          className={cn("block h-full w-full object-cover transition-transform group-hover:scale-[1.01]", big && "max-h-[340px] object-contain")}
          style={big && w && h ? { aspectRatio: `${w} / ${h}` } : undefined} />
      )}
    </button>
  );
}

/** 多图网格：1 张大图；2–4 张两列；更多显示前 4 张 + 「+N」。非图片附件列成文件卡。 */
export function Attachments({ files }: { files: FileMeta[] }) {
  const open = useUI((s) => s.openPreview);
  const imgs = files.filter(isImage);
  const others = files.filter((f) => !isImage(f));
  const all = [...imgs, ...others];
  const pv = all.filter(canPreview);
  return (
    <div className="flex flex-col gap-2">
      {imgs.length === 1 ? (
        <div className="max-w-[min(520px,100%)]">
          <Thumb f={imgs[0] as FileMeta} big onOpen={() => open(pv, 0)} className="w-fit max-w-full" />
          {(imgs[0] as FileMeta).caption ? <div className="mt-1 text-body-sm text-muted">{(imgs[0] as FileMeta).caption}</div> : null}
        </div>
      ) : imgs.length > 1 ? (
        <div className="grid max-w-[min(520px,100%)] grid-cols-2 gap-1.5" role="group" aria-label={`${imgs.length} 张图片`}>
          {imgs.slice(0, 4).map((f, i) => (
            <div key={f.id} className="relative aspect-[4/3]">
              <Thumb f={f} onOpen={() => open(pv, i)} className="h-full w-full" />
              {i === 3 && imgs.length > 4 ? <span className="pointer-events-none absolute inset-0 flex items-center justify-center rounded-xl bg-black/45 text-lg font-semibold text-white">+{imgs.length - 4}</span> : null}
            </div>
          ))}
        </div>
      ) : null}
      {others.map((f) => <FileCard key={f.id} f={f} all={all} />)}
    </div>
  );
}
