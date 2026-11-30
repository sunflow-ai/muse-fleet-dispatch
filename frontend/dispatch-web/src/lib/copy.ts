// 复制（2026-11-06 copyfix 同一降级链）：http 内网不是安全上下文 →
// ① navigator.clipboard ② 隐藏 textarea + execCommand ③ 弹框全选让用户按 ⌘C / Ctrl+C（手机长按「拷贝」）。
type Manual = (text: string, label: string) => void;
let manual: Manual = () => undefined;
export const setManualCopy = (fn: Manual) => { manual = fn; };

export function execCopy(text: string): boolean {
  const ta = document.createElement("textarea");
  ta.value = text;
  ta.setAttribute("readonly", "");
  ta.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px;";
  // Radix 对话框打开时焦点被困在对话框里：挂到对话框内才能选中
  (document.querySelector("[role=dialog]") ?? document.body).appendChild(ta);
  const prev = document.activeElement as HTMLElement | null;
  ta.focus({ preventScroll: true });
  ta.select();
  ta.setSelectionRange(0, text.length);
  let ok = false;
  try { ok = document.execCommand("copy"); } catch { ok = false; }
  ta.remove();
  prev?.focus?.({ preventScroll: true });
  return ok;
}

export async function copyText(text: string, label = ""): Promise<"clipboard" | "exec" | "manual"> {
  if (window.isSecureContext && navigator.clipboard?.writeText) {
    try { await navigator.clipboard.writeText(text); return "clipboard"; } catch { /* 降级 */ }
  }
  if (execCopy(text)) return "exec";
  manual(text, label);
  return "manual";
}
