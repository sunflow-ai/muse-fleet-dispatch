// Toast 门面：sonner 不进首包（≈70KB 源码），第一次弹 toast 或空闲时才加载。
// sonner 的 ToastState 在 <Toaster> 订阅时会回放已创建的 toast，所以 Toaster 晚挂载也不丢。
// 规范：success = 操作完成（2–4 字动词 + 宾语，如「已复制」）；error = 失败原因 + 下一步；message = 中性提示；warning = 需要留意但已完成。
import type { ExternalToast } from "sonner";

type Sonner = typeof import("sonner");
let mod: Promise<Sonner> | null = null;
export const loadSonner = (): Promise<Sonner> => (mod ??= import("sonner"));

type Msg = Parameters<Sonner["toast"]>[0];
const call = (fn: (t: Sonner["toast"]) => unknown) => { void loadSonner().then((m) => fn(m.toast)); };

export const toast = Object.assign(
  (msg: Msg, o?: ExternalToast) => call((t) => t(msg, o)),
  {
    success: (msg: Msg, o?: ExternalToast) => call((t) => t.success(msg, o)),
    error: (msg: Msg, o?: ExternalToast) => call((t) => t.error(msg, o)),
    message: (msg: Msg, o?: ExternalToast) => call((t) => t.message(msg, o)),
    warning: (msg: Msg, o?: ExternalToast) => call((t) => t.warning(msg, o)),
    dismiss: (id?: string | number) => call((t) => t.dismiss(id)),
  },
);
