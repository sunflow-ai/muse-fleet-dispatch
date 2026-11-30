// 版本检测（与 ui3 decfix 同口径）：标签页长期不刷新会一直跑旧前端。每 60 秒、以及切回前台时，
// 重新拿一次页面 HTML，比对入口脚本的 hash；变了（包括回滚成旧版 ui3）就提示刷新；页面在后台且没有草稿 / 未发出的消息时直接刷新。
import { useEffect } from "react";
import { toast } from "@/lib/toast";
import { useUI } from "@/store/ui";

const ENTRY = /static\/dispatch\/app\/assets\/(index-[\w-]+\.js)/;

export function entryOf(html: string): string | null {
  return ENTRY.exec(html)?.[1] ?? null;
}

/** 当前页面自己的入口脚本（开发模式 / 测试里没有 → null，不检测）。 */
export function myEntry(doc: Document = document): string | null {
  const src = doc.querySelector<HTMLScriptElement>('script[type="module"][src*="app/assets/index-"]')?.getAttribute("src") ?? "";
  return entryOf(src.replace(/^.*?(static\/dispatch\/)/, "$1"));
}

/** 服务端页面和自己不同 → true。拿到的不是页面（登录失效被重定向、出错）不算变化。 */
export function isChanged(mine: string | null, html: string): boolean {
  if (!mine || !/<html/i.test(html)) return false;
  const e = entryOf(html);
  return e !== mine;
}

/** 有没有会丢的东西：输入框草稿、发送中 / 发送失败的消息。 */
export function hasUnsaved(): boolean {
  const s = useUI.getState();
  return Object.values(s.drafts).some((v) => !!v && !!v.trim()) || Object.values(s.pending).some((l) => l.length > 0);
}

export async function checkOnce(mine: string | null, opts: { fetcher?: typeof fetch; reload?: () => void; hidden?: () => boolean } = {}): Promise<"same" | "reload" | "prompt" | "skip"> {
  if (!mine) return "skip";
  const f = opts.fetcher ?? fetch;
  let html = "";
  try {
    const r = await f(location.pathname, { credentials: "same-origin", cache: "no-store", redirect: "manual" });
    if (!r.ok || !/text\/html/.test(r.headers.get("content-type") || "")) return "skip";
    html = await r.text();
  } catch {
    return "skip";
  }
  if (!isChanged(mine, html)) return "same";
  const hidden = opts.hidden ? opts.hidden() : document.hidden;
  const reload = opts.reload ?? (() => location.reload());
  if (hidden && !hasUnsaved()) { reload(); return "reload"; }
  toast("调度面板已更新，刷新后生效", { id: "dsp-update", duration: Infinity, action: { label: "刷新", onClick: reload } });
  return "prompt";
}

export function useVersionCheck(every = 60000) {
  useEffect(() => {
    const mine = myEntry();
    if (!mine) return;
    let done = false;
    const run = () => { if (!done) void checkOnce(mine).then((r) => { if (r === "prompt" || r === "reload") done = true; }); };
    const t = setInterval(run, every);
    const vis = () => { if (!document.hidden) run(); };
    document.addEventListener("visibilitychange", vis);
    return () => { clearInterval(t); document.removeEventListener("visibilitychange", vis); };
  }, [every]);
}
