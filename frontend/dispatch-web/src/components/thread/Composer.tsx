import { forwardRef, useEffect, useImperativeHandle, useLayoutEffect, useRef, useState } from "react";
import { ArrowUp, FileText, Loader2, Paperclip, Square, X } from "lucide-react";
import { toast } from "@/lib/toast";
import { ACCEPT, fmtSize, isImage, MAX_FILES, pickFiles } from "@/lib/attach";
import { useUI } from "@/store/ui";
import { cn } from "@/lib/util";
import { Kbd } from "@/components/ui/misc";
import { useMedia } from "@/app/hooks";

export const TEMPLATES = [
  { label: "例行巡检", text: "例行巡检：检查这台机器的磁盘、内存、负载和 systemd 失败的服务，把异常列出来，不要做任何修改。" },
  { label: "同步并测试", text: "同步代码：到 ~/tools/workbench 拉最新代码，跑一遍 python3 -m pytest tests/ -q，只汇报结果，不要提交、不要改文件。" },
  { label: "整理日报", text: "整理日报：汇总今天这台机器上发生的事，写成 5 条以内的中文日报。" },
];

export interface ComposerHandle { focus: () => void; setText: (t: string) => void }

export const Composer = forwardRef<ComposerHandle, {
  draftKey: string; placeholder: string; max: number; disabled?: boolean; disabledHint?: string; templates?: boolean;
  hint?: string; onSend: (text: string, files?: File[]) => Promise<boolean | void> | boolean | void; busy?: boolean;
  onInterrupt?: () => void;
}>(function Composer({ draftKey, placeholder, max, disabled, disabledHint, templates, hint, onSend, busy, onInterrupt }, ref) {
  const draft = useUI((s) => s.drafts[draftKey] ?? "");
  const setDraft = useUI((s) => s.setDraft);
  const [text, setText] = useState(draft);
  // 待发送附件：图片带缩略图（objectURL），其他文件只显示文件名 + 大小
  const [imgs, setImgs] = useState<{ f: File; key: string; url?: string }[]>([]);
  const fileRef = useRef<HTMLInputElement>(null);
  const mkItem = (f: File) => ({ f, key: `${f.name}-${f.size}-${Math.random().toString(36).slice(2, 8)}`, url: isImage(f) ? URL.createObjectURL(f) : undefined });
  const addFiles = (list: FileList | File[]) => {
    const { ok, rejected } = pickFiles([...list], imgs.length);
    if (ok.length) setImgs((cur) => [...cur, ...ok.map(mkItem)]);
    if (rejected.length) toast.warning(`${rejected.length} 个文件没加上`, { description: rejected.slice(0, 3).map((x) => `${x.f.name}：${x.why}`).join("；") + (rejected.length > 3 ? " …" : "") + `。支持图片、PDF、文本/代码、zip/office，单个 25MB 内，最多 ${MAX_FILES} 个` });
  };
  const dropImg = (key: string) => setImgs((cur) => { cur.filter((x) => x.key === key).forEach((x) => x.url && URL.revokeObjectURL(x.url)); return cur.filter((x) => x.key !== key); });
  const ta = useRef<HTMLTextAreaElement>(null);
  // 手机：占位文案去掉「Enter 发送…」尾巴（软键盘上的发送键已说明），避免占位折三行把输入框撑高
  const narrow = useMedia("(max-width: 767px)");
  const ph = narrow ? placeholder.replace(/（Enter[^）]*）$/, "") : placeholder;
  const composing = useRef(false);
  // 切机器 / 切会话：草稿跟着换（每台机器、每个会话各一份，刷新不丢）
  useEffect(() => { setText(useUI.getState().drafts[draftKey] ?? ""); }, [draftKey]);
  useLayoutEffect(() => {
    const el = ta.current;
    if (!el) return;
    el.style.height = "auto";
    el.style.height = Math.min(el.scrollHeight, Math.max(120, window.innerHeight * 0.4)) + "px";
  }, [text]);
  useImperativeHandle(ref, () => ({ focus: () => ta.current?.focus(), setText: (t: string) => { setText(t); setDraft(draftKey, t); ta.current?.focus(); } }), [draftKey, setDraft]);
  const change = (v: string) => { setText(v); setDraft(draftKey, v); };
  const over = text.length > max;
  const can = !disabled && (!!text.trim() || imgs.length > 0) && !over;
  const send = async () => {
    if (!can) return;
    const v = text.trim();
    const files = imgs.map((x) => x.f);
    change("");
    imgs.forEach((x) => x.url && URL.revokeObjectURL(x.url));
    setImgs([]);
    const ok = await onSend(v, files);
    if (ok === false) { change(v); setImgs(files.map(mkItem)); }
  };
  return (
    <form className="safe-b bg-gradient-to-t from-bg via-bg to-bg/0 px-3 pt-2 pb-2 md:px-6 md:pb-3" onSubmit={(e) => { e.preventDefault(); void send(); }} aria-label="输入框">
      {templates && !text ? (
        <div className="scroll-thin mx-auto mb-2 flex max-w-[860px] gap-1.5 overflow-x-auto" aria-label="模板">
          {TEMPLATES.map((t) => (
            <button key={t.label} type="button" disabled={disabled} onClick={() => change(t.text)}
              className="tap h-7 shrink-0 rounded-full border border-line-2 bg-panel px-3 text-body-sm text-fg-2 shadow-xs transition-colors duration-[var(--dur-1)] hover:border-line-strong hover:bg-hover hover:text-fg disabled:opacity-50">{t.label}</button>
          ))}
        </div>
      ) : null}
      {imgs.length ? (
        <div className="mx-auto mb-2 flex max-w-[860px] gap-2 overflow-x-auto pt-1.5" aria-label="待发送文件">
          {imgs.map((x) => (
            <div key={x.key} className="relative shrink-0">
              {x.url ? (
                <img src={x.url} alt={x.f.name} className="h-16 w-16 rounded-lg border border-line object-cover shadow-xs" />
              ) : (
                <div className="flex h-16 w-48 items-center gap-2 rounded-lg border border-line bg-panel px-2.5 shadow-xs" title={x.f.name}>
                  <FileText className="size-5 shrink-0 text-muted" aria-hidden />
                  <div className="min-w-0">
                    <div className="truncate text-body-sm text-fg">{x.f.name}</div>
                    <div className="tnum text-caption text-faint">{fmtSize(x.f.size)}</div>
                  </div>
                </div>
              )}
              <button type="button" onClick={() => dropImg(x.key)} aria-label={`移除 ${x.f.name}`}
                className="tap absolute -top-1.5 -right-1.5 inline-flex size-5 items-center justify-center rounded-full border border-line bg-panel text-muted shadow-sm hover:text-bad"><X className="size-3" /></button>
            </div>
          ))}
        </div>
      ) : null}
      <div className={cn("mx-auto flex max-w-[860px] items-end gap-1.5 rounded-2xl border bg-panel px-2 py-1.5 shadow-card transition-[border-color,box-shadow] duration-[var(--dur-2)] focus-within:border-accent focus-within:shadow-[0_0_0_3px_color-mix(in_srgb,var(--accent)_16%,transparent),var(--shadow)]", over ? "border-bad" : "border-line-2")}>
        <input ref={fileRef} type="file" accept={ACCEPT} multiple hidden aria-hidden
          onChange={(e) => { if (e.target.files) addFiles(e.target.files); e.target.value = ""; }} />
        <button type="button" disabled={disabled} onClick={() => fileRef.current?.click()} aria-label="发文件" title="发文件：图片、PDF、文本/代码、zip/office，单个 25MB 内（也可直接粘贴）"
          className="tap mb-0.5 inline-flex size-8 shrink-0 items-center justify-center rounded-xl text-muted transition-colors duration-[var(--dur-1)] hover:bg-hover hover:text-fg disabled:opacity-30">
          <Paperclip className="size-4" />
        </button>
        <textarea
          ref={ta} value={text} rows={1} disabled={disabled} placeholder={disabled ? disabledHint : ph} enterKeyHint="send" aria-label={placeholder + "（Enter 发送，Shift+Enter 换行）"}
          onChange={(e) => change(e.target.value)}
          onPaste={(e) => { const items = e.clipboardData?.items; if (!items) return; const fs: File[] = []; for (const it of items) if (it.kind === "file") { const f = it.getAsFile(); if (f) fs.push(f); } if (fs.length) { e.preventDefault(); addFiles(fs); } }}
          onCompositionStart={() => { composing.current = true; }} onCompositionEnd={() => { composing.current = false; }}
          onKeyDown={(e) => {
            if (e.key !== "Enter" || e.shiftKey || e.altKey) return;
            // 中文输入法选词时的 Enter 不发送
            if (composing.current || e.nativeEvent.isComposing || e.keyCode === 229) return;
            e.preventDefault();
            void send();
          }}
          className="composer-ta scroll-thin max-h-[40vh] min-h-9 flex-1 resize-none bg-transparent px-1 py-1.5 text-[16px] leading-6 outline-none placeholder:text-faint disabled:cursor-not-allowed md:text-body-lg"
        />
        {busy && !text.trim() && onInterrupt ? (
          <button type="button" onClick={onInterrupt} aria-label="停止生成" title="停止生成"
            className="tap mb-0.5 inline-flex size-8 shrink-0 items-center justify-center rounded-xl bg-bad-soft text-bad ring-1 ring-bad/25 transition-colors duration-[var(--dur-1)] hover:bg-bad/20">
            <Square className="size-3.5 fill-current" />
          </button>
        ) : (
          <button type="submit" disabled={!can} aria-label={busy ? "打断并发送" : "发送"} title={busy ? "打断并发送（Enter）" : "发送（Enter）"}
            className={cn("tap mb-0.5 inline-flex size-8 shrink-0 items-center justify-center rounded-xl bg-accent text-accent-fg shadow-sm transition-[background-color,opacity,transform] duration-[var(--dur-1)] hover:bg-accent-hover active:scale-95 disabled:bg-active disabled:text-faint disabled:shadow-none",
              busy && "bg-warn text-warn-fg hover:bg-warn")}>
            {busy && !text.trim() ? <Loader2 className="size-4 animate-spin" /> : <ArrowUp className="size-4" />}
          </button>
        )}
      </div>
      <div className="mx-auto mt-1.5 flex max-w-[860px] items-center gap-2 px-1.5 text-caption text-faint">
        {/* 桌面右侧已有按键提示：默认的「Enter 发送…」在桌面不重复显示，只显示状态类提示（正在回复 / 排队中） */}
        <span className={cn("min-w-0 flex-1 truncate", hint?.startsWith("Enter 发送") && "md:invisible")}>{hint}</span>
        {text.length ? <span className={cn("tnum", over && "font-medium text-bad")}>{text.length}{over ? ` / 上限 ${max}` : " 字"}</span> : null}
        <span className="hidden items-center gap-1 md:flex"><Kbd>Enter</Kbd>发送<Kbd>⇧</Kbd><Kbd>Enter</Kbd>换行</span>
      </div>
    </form>
  );
});
