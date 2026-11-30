// 直通客户端管道 (Live Pipe Client)
// 实现前端与后端无头浏览器的高性能全双工直通交互，零 DB 锁、零队头排队。
// v2（2026-11-17）：冻结 SSE schema（§2.3.5）+ 发送状态机（§2.7.1）+ seq 游标（§2.3.4）。
// 兼容：旧 daemon（无 seq / 无 turn-state / sent 事件无回执字段）下全部回退到 v1 行为。

import { detectApiRoot, getCsrf } from "./api";
import { directFor, reportDirectFailure, reportDirectSuccess, type DirectTarget } from "./direct";
import { makeTraceId, type SendState } from "./sendStates";

export interface LiveMessage {
  id: string;
  role: "user" | "assistant" | "system" | "unknown";
  text: string;
  buttons?: string[];
  images?: string[];
  files?: string[];
  timestamp?: string | null;
  client_msg_id?: string;
  /** failed：网页显示「未确认送达」；unconfirmed：超时未在网页出现；unknown：已开始键入但连接中断，等网页确认 */
  delivery?: "failed" | "unconfirmed" | "unknown";
  /** 本地乐观消息的发送时刻（ms） */
  sent_at?: number;
  /** v2：日志序号（daemon A2 提供；provisional 为 null；旧 daemon 无此字段） */
  seq?: number | null;
  platform_id?: string;
  /** v2：在途临时候选（id 为 prov-<cid>），完成时被正式消息替换（§2.3.4） */
  provisional?: boolean;
  /** v2：发送状态机（sendStates.ts），只对本地乐观消息 / 在途轮次有值 */
  send_state?: SendState;
  /** v2：失败原因 code（冻结枚举 §2.3.5），send_state=failed 时有值 */
  send_error?: string;
  /** v2：done 事件带 truncated（900s 生成超时被截断） */
  truncated?: boolean;
  /** v2：轮次被显式打断，正文只保留了部分 */
  interrupted?: boolean;
  trace_id?: string;
  dom_msg_id?: string;
  /** unknown 已自动查过 3 次仍未确认（此时出现「重新检查」+「重试」按钮） */
  unknown_exhausted?: boolean;
}

export class LivePipeMessageAccumulator {
  private text = "";
  private done = false;
  private buttons: string[] = [];

  pushDelta(delta: string) {
    if (!delta) return;
    this.text += delta;
  }

  finish(fullText?: string) {
    if (fullText !== undefined && fullText !== null) {
      this.text = fullText;
    }
    this.done = true;
  }

  getText(): string {
    return this.text;
  }

  isDone(): boolean {
    return this.done;
  }

  setButtons(btns: string[]) {
    this.buttons = [...(btns || [])];
  }

  getButtons(): string[] {
    return this.buttons;
  }

  reset() {
    this.text = "";
    this.done = false;
    this.buttons = [];
  }
}

export interface LivePipeEnv {
  root?: string;
  fetchFn?: typeof fetch;
  /** v2：带 seq 游标拉增量（daemon A2；旧 daemon 忽略该参数，返回全量） */
  sinceSeq?: number;
  /** 强制穿透 daemon 缓存刮取 DOM（切机 / 手动刷新） */
  force?: boolean;
}

function resolveEnv(opts?: LivePipeEnv) {
  const root = opts?.root ?? detectApiRoot();
  const fetchFn = opts?.fetchFn ?? (typeof fetch !== "undefined" ? fetch : undefined);
  return { root, fetchFn };
}

/** 轮询失败阈值（冻结 §2.7.2）：2 次 →「连接不稳定」，5 次 →「已断开」横幅。 */
export const POLL_FAIL_DEGRADED = 2;
export const POLL_FAIL_DOWN = 5;
/** 轮询持续失败时，「正在回复」最多再粘 30 秒，之后强制置 false（F4 修复）。 */
export const POLL_STUCK_RUNNING_MS = 30_000;

export type PollHealth = "healthy" | "degraded" | "down";
export function pollHealth(fails: number): PollHealth {
  if (fails >= POLL_FAIL_DOWN) return "down";
  if (fails >= POLL_FAIL_DEGRADED) return "degraded";
  return "healthy";
}

/** 失败退避：2s → 4s → 8s → 最大 15s（冻结 §2.7.2）；成功后复位。 */
export function pollBackoffMs(fails: number): number {
  if (fails <= 0) return 0;
  return Math.min(15_000, 2000 * 2 ** (fails - 1));
}

/**
 * 历史拉取结果（判别式，§2.7.2）：ok:false 与「无变化」不再是同一形状——
 * 调用方终于能区分 502 与安静轮询（F3 修复）。两个分支都是数组，旧的 res.length / res.changed 用法照常。
 */
export type LiveHistoryOk = LiveMessage[] & {
  ok: true;
  version?: string;
  changed?: boolean;
  /** 守护进程是否正在执行该账号的生成（以服务端为准） */
  generating?: boolean;
  /** v2：本机最新 seq（A2 提供；下次轮询带 since_seq 用） */
  seq?: number;
  last_change_at?: number;
};
export type LiveHistoryErr = LiveMessage[] & {
  ok: false;
  error: string;
  changed: false;
  version?: undefined;
  generating?: undefined;
  seq?: undefined;
  last_change_at?: undefined;
};
export type LiveHistoryResult = LiveHistoryOk | LiveHistoryErr;

const histErr = (error: string): LiveHistoryErr =>
  Object.assign([] as LiveMessage[], { ok: false as const, error, changed: false as const });

// ---------------------------------------------------------------------------
// 盒子直连（2026-11-17）：bases 里有的账号（5 个盒子账号）直接调盒子 daemon 公开
// 接口，不经 workbench 网关与 SSH 隧道；bases 里没有的账号（controller 本机
// agent-alpha/agent-beta）与取不到配置时走原有后端路径。直连失败（公开端口未建、
// 盒子冷却、网络/CORS 异常）时回退到后端网关——同一 daemon，行为一致，面板
// 不因此断线。直连只在生产调用时启用：注入了 fetchFn（测试）一律走后端路径。
// ---------------------------------------------------------------------------

/** 直连失败只告警一次（成功后复位），避免每轮轮询刷屏；告警里绝不含令牌。 */
const directWarned = new Set<string>();
function warnDirectOnce(account: string, what: string, err: unknown) {
  if (directWarned.has(account)) return;
  directWarned.add(account);
  console.warn(`[direct] ${what} failed for ${account}, falling back to gateway:`, err);
}
function clearDirectWarn(account: string) {
  directWarned.delete(account);
}

/** 直连历史超时（ms）：网关 HISTORY_TIMEOUT 是 12s，直连快速失败（2s），失败/超时后立即回退后端网关并触发熔断。 */
export const DIRECT_HISTORY_TIMEOUT_MS = 2_000;

/** 与网关 handle_history 相同的消息过滤：非空消息全保留；最新一条 assistant 即使暂为空也保留（显示正在打字）。 */
function filterHistoryMessages(rawMsgs: LiveMessage[]): LiveMessage[] {
  const total = rawMsgs.length;
  return rawMsgs.filter((m, idx) => {
    const hasContent = !!((m.text || "").trim() || m.buttons?.length || m.images?.length || m.files?.length);
    return hasContent || (idx === total - 1 && m.role === "assistant");
  });
}

function historyOk(data: {
  messages?: LiveMessage[]; version?: string; changed?: boolean; generating?: boolean;
  seq?: number; last_change_at?: number;
}): LiveHistoryOk {
  if (data.changed === false) {
    return Object.assign([] as LiveMessage[], {
      ok: true as const, version: data.version, changed: false as const, generating: data.generating ?? undefined,
      seq: typeof data.seq === "number" ? data.seq : undefined,
      last_change_at: typeof data.last_change_at === "number" ? data.last_change_at : undefined,
    });
  }
  const msgs = filterHistoryMessages((data.messages || []) as LiveMessage[]);
  return Object.assign(msgs, {
    ok: true as const, version: data.version, changed: true as const, generating: data.generating ?? undefined,
    seq: typeof data.seq === "number" ? data.seq : undefined,
    last_change_at: typeof data.last_change_at === "number" ? data.last_change_at : undefined,
  });
}

/**
 * 直连拉历史：GET {base}/api/messages（与试点页同款调用，limit=50 与网关一致）。
 * 返回 null = 直连没通（网络失败/超时/HTTP 错误），调用方回退到后端网关；
 * 其余一律返回 LiveHistoryResult（changed:false 也是正常结果，不是失败）。
 */
async function fetchDirectHistory(
  direct: DirectTarget,
  account: string,
  sinceVersion: string | undefined,
  sinceSeq: number | undefined,
  fetchFn: typeof fetch,
  force?: boolean,
): Promise<LiveHistoryResult | null> {
  let url = `${direct.base}/api/messages?limit=50&machine_id=${encodeURIComponent(account)}`;
  if (sinceSeq !== undefined && sinceSeq !== null) {
    url += `&since_seq=${encodeURIComponent(String(sinceSeq))}`;
  } else if (sinceVersion) {
    url += `&since_version=${encodeURIComponent(sinceVersion)}`;
  }
  if (force) {
    url += `&force=true`;
  }
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), DIRECT_HISTORY_TIMEOUT_MS);
  try {
    const res = await fetchFn(url, {
      credentials: "omit",
      signal: ctrl.signal,
      headers: { Accept: "application/json", Authorization: `Bearer ${direct.token}` },
    });
    if (!res.ok) {
      reportDirectFailure(account);
      return null;
    }
    const data = await res.json();
    clearDirectWarn(account);
    reportDirectSuccess(account);
    return historyOk(data);
  } catch (err) {
    warnDirectOnce(account, "history", err);
    reportDirectFailure(account);
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * 直接从无头浏览器 DOM 拉取当前真实历史 (单一真相源)
 * v2：带 sinceSeq 时走增量（只返回 seq > N 的消息 + provisional）；否则走 since_version 全量。
 */
export async function fetchLiveHistory(
  account = "agent-alpha",
  sinceVersionOrOpts?: string | LivePipeEnv,
  opts?: LivePipeEnv
): Promise<LiveHistoryResult> {
  const sinceVersion = typeof sinceVersionOrOpts === "string" ? sinceVersionOrOpts : undefined;
  const actualOpts = typeof sinceVersionOrOpts === "object" ? sinceVersionOrOpts : opts;
  const { root, fetchFn } = resolveEnv(actualOpts);
  if (!fetchFn) {
    return histErr("no fetch");
  }
  // 直连优先（生产调用才启用；注入 fetchFn 的测试走后端路径）：直连没通则回退后端网关。
  if (!actualOpts?.fetchFn) {
    const direct = await directFor(account);
    if (direct) {
      const dRes = await fetchDirectHistory(
        direct,
        account,
        sinceVersion,
        actualOpts?.sinceSeq,
        fetchFn,
        actualOpts?.force,
      );
      if (dRes !== null) return dRes;
    }
  }
  let url = `${root}/v1/dispatch/live/${encodeURIComponent(account)}/history`;
  const sinceSeq = actualOpts?.sinceSeq;
  if (sinceSeq !== undefined && sinceSeq !== null) {
    url += `?since_seq=${encodeURIComponent(String(sinceSeq))}`;
  } else if (sinceVersion) {
    url += `?since_version=${encodeURIComponent(sinceVersion)}`;
  }
  if (actualOpts?.force) {
    url += (url.includes("?") ? "&" : "?") + "force=true";
  }
  try {
    const res = await fetchFn(url, {
      credentials: "same-origin",
      headers: {
        Accept: "application/json",
      },
    });
    if (!res.ok) {
      let detail = "";
      try {
        const d = (await res.json()) as { error?: string; detail?: string };
        detail = d?.error ?? d?.detail ?? "";
      } catch {
        /* 非 JSON 错误体 */
      }
      return histErr(detail || `HTTP ${res.status}`);
    }
    const data = await res.json();
    if (data.changed === false) {
      const empty: LiveHistoryOk = Object.assign([] as LiveMessage[], {
        ok: true as const, version: data.version, changed: false as const, generating: data.generating ?? undefined,
        seq: typeof data.seq === "number" ? data.seq : undefined,
        last_change_at: typeof data.last_change_at === "number" ? data.last_change_at : undefined,
      });
      return empty;
    }
    const msgs = (data.messages || []) as LiveMessage[];
    const result: LiveHistoryOk = Object.assign(msgs, {
      ok: true as const, version: data.version, changed: true as const, generating: data.generating ?? undefined,
      seq: typeof data.seq === "number" ? data.seq : undefined,
      last_change_at: typeof data.last_change_at === "number" ? data.last_change_at : undefined,
    });
    return result;
  } catch (err) {
    console.warn("fetchLiveHistory failed:", err);
    return histErr(String(err));
  }
}

/**
 * 主动打断无头浏览器当前生成 (点击网页 Stop 按钮)
 */
export async function interruptLiveGeneration(
  account = "agent-alpha",
  opts?: LivePipeEnv
): Promise<boolean> {
  const { root, fetchFn } = resolveEnv(opts);
  if (!fetchFn) return false;
  const url = `${root}/v1/dispatch/live/${encodeURIComponent(account)}/interrupt`;
  const csrf = getCsrf();
  try {
    const res = await fetchFn(url, {
      method: "POST",
      credentials: "same-origin",
      headers: {
        "Content-Type": "application/json",
        ...(csrf ? { "X-WB-CSRF": csrf } : {}),
      },
      body: JSON.stringify({ machine_id: account }),
    });
    if (!res.ok) return false;
    const data = await res.json();
    return !!data.ok;
  } catch (err) {
    console.warn("interruptLiveGeneration failed:", err);
    return false;
  }
}

/** 送达回执（§2.2.1）：daemon 确认消息已进 DOM。旧 daemon 也有 sent 事件，但无 dom_msg_id/seq。 */
export interface SendReceipt {
  dom_msg_id?: string;
  seq?: number;
  client_msg_id: string;
}
export interface SendErrorInfo {
  /** daemon error code（冻结枚举）/ http_<status> / connect_timeout / network / stream_stalled */
  code?: string;
  /** terminal=true：daemon 明确说失败了（可直接重试）；false：outcome 未知（走恢复流程） */
  terminal: boolean;
}
export interface SendDoneMeta {
  truncated?: boolean;
  reply_seq?: number | null;
}

export interface SendLiveCallbacks {
  interrupt?: boolean;
  client_msg_id?: string;
  trace_id?: string;
  /** 已上传附件的 file id（api.uploadImage 返回的 file.id）；网关解析成服务器路径再交给 daemon */
  attachments?: string[];
  onStatus?: (status: string) => void;
  onDelta?: (chunk: string) => void;
  onDone?: (fullText: string, meta?: SendDoneMeta) => void;
  onError?: (err: string, info?: SendErrorInfo) => void;
  /** 送达回执：只有它能把消息标为 sent */
  onSent?: (receipt: SendReceipt) => void;
  /** 显式打断（terminal）：partial 为已累积的回复正文，保留展示 */
  onInterrupted?: (partialText: string) => void;
  /** 流在无 terminal 事件时结束（裸 EOF / gateway_error / 读错误）：绝不按完成处理 */
  onUnknown?: (partialText: string, info?: { code?: string }) => void;
  /** 409 去重：同一 client_msg_id 已发过，带回已记录的回执（不是错误） */
  onAlreadySent?: (receipt: SendReceipt) => void;
  /** 审批卡到达（按钮随后经历史轮询出现；面板可立即高亮/提示） */
  onApproval?: (buttons: string[], question?: string, text?: string) => void;
  /** 重连恢复：以 text_so_far 替换（非追加）本地累积正文 */
  onResumed?: (textSoFar: string) => void;
}

export interface SendLiveOpts extends LivePipeEnv {
  /** 连接阶段超时 ms（默认 10000，冻结 §2.2.2）；流阶段由 watchdog 管 */
  connectTimeoutMs?: number;
  /** 流静默看门狗 ms（默认 60000，冻结 §2.2.2）；测试可注入短值 */
  watchdogMs?: number;
}

type StreamCallbacks = Pick<SendLiveCallbacks, "onStatus" | "onDelta" | "onDone" | "onError" | "onSent" | "onInterrupted" | "onUnknown" | "onApproval" | "onResumed">;

/**
 * SSE 消费循环（sendLiveInput / resumeLiveInput 共用）。
 * 终结规则（冻结 §2.3.5）：只有 done / error / interrupted 是 terminal；
 * gateway_error、裸 EOF、读错误、看门狗超时一律走 onUnknown / 非终结 onError。
 */
async function consumeStream(
  res: Response,
  clientMsgId: string,
  cbs: StreamCallbacks,
  watchdogMs: number,
): Promise<void> {
  const body = res.body;
  if (!body) {
    cbs.onUnknown?.("");
    return;
  }
  const reader = body.getReader();
  const cancelReader = () => {
    const c = (reader as unknown as { cancel?: unknown }).cancel;
    if (typeof c === "function") {
      try {
        void (c as () => unknown).call(reader);
      } catch {
        /* mock reader 无 cancel */
      }
    }
  };
  const decoder = new TextDecoder("utf-8");
  let fullText = "";
  let buf = "";
  let terminated = false;
  // 返回 true 表示流已终结（调用方应立即返回）
  const handleLine = (line: string): boolean => {
    const trimmed = line.trim();
    if (!trimmed.startsWith("data:")) return false;
    const jsonStr = trimmed.slice(5).trim();
    if (!jsonStr) return false;
    let evt: any;
    try {
      evt = JSON.parse(jsonStr);
    } catch {
      return false;
    }
    if (evt.type === "status" && evt.status) {
      const st = String(evt.status);
      cbs.onStatus?.(st);
      if (st === "sent") {
        cbs.onSent?.({
          dom_msg_id: typeof evt.dom_msg_id === "string" ? evt.dom_msg_id : undefined,
          seq: typeof evt.seq === "number" ? evt.seq : undefined,
          client_msg_id: typeof evt.client_msg_id === "string" ? evt.client_msg_id : clientMsgId,
        });
      } else if (st === "resumed") {
        cbs.onResumed?.(typeof evt.text_so_far === "string" ? evt.text_so_far : "");
      }
    } else if (evt.type === "delta" && evt.text) {
      fullText += evt.text;
      cbs.onDelta?.(evt.text);
    } else if (evt.type === "approval_required") {
      const btns = Array.isArray(evt.buttons) ? evt.buttons.map(String) : [];
      cbs.onApproval?.(
        btns,
        typeof evt.approval_question === "string" ? evt.approval_question : undefined,
        typeof evt.text === "string" ? evt.text : undefined,
      );
    } else if (evt.type === "done") {
      terminated = true;
      cbs.onDone?.(evt.full_text ?? fullText, {
        truncated: evt.truncated === true,
        reply_seq: typeof evt.reply_seq === "number" ? evt.reply_seq : null,
      });
      return true;
    } else if (evt.type === "error") {
      terminated = true;
      cbs.onError?.(evt.message || "Unknown error", { code: typeof evt.code === "string" ? evt.code : undefined, terminal: true });
      return true;
    } else if (evt.type === "interrupted") {
      terminated = true;
      cbs.onInterrupted?.(fullText);
      return true;
    } else if (evt.type === "gateway_error") {
      // 网关代发的断流信号：非终结，走 unknown 恢复流程（§2.3.5）
      terminated = true;
      cbs.onUnknown?.(fullText, { code: typeof evt.code === "string" ? evt.code : "gateway_error" });
      return true;
    }
    return false;
  };
  const readWithWatchdog = async (): Promise<{ done: boolean; value?: Uint8Array } | "timeout"> => {
    let timer: ReturnType<typeof setTimeout> | undefined;
    try {
      return await Promise.race([
        reader.read(),
        new Promise<"timeout">((resolve) => {
          timer = setTimeout(() => resolve("timeout"), watchdogMs);
        }),
      ]);
    } finally {
      clearTimeout(timer);
    }
  };
  try {
    while (true) {
      const r = await readWithWatchdog();
      if (r === "timeout") {
        cancelReader();
        cbs.onError?.("stream stalled", { code: "stream_stalled", terminal: false });
        return;
      }
      if (r.done) break;
      // 跨 read 缓存半行：一行 JSON 被拆成两次读取时不能丢 delta / done
      buf += decoder.decode(r.value, { stream: true });
      let nl = buf.indexOf("\n");
      while (nl >= 0) {
        const line = buf.slice(0, nl);
        buf = buf.slice(nl + 1);
        if (handleLine(line)) return;
        nl = buf.indexOf("\n");
      }
    }
    buf += decoder.decode();
    if (buf && handleLine(buf)) return;
  } catch {
    if (!terminated) {
      cbs.onUnknown?.(fullText);
      return;
    }
    return;
  }
  if (terminated) return;
  // 裸 EOF：无 terminal 事件，绝不按完成处理（F2 修复——旧代码这里调 onDone(partial)）
  cbs.onUnknown?.(fullText);
}

/**
 * 直连发送：POST {base}/api/chat（与试点页同款调用，payload 与网关转发给 daemon
 * 的一致）。返回 true = 直连没通（建连失败/超时/非 200 非 409 响应），调用方回退
 * 后端网关（同一 client_msg_id，daemon 按 cid 去重，不会重复发送）；返回 false =
 * 已处理（流已消费，或 409 去重已交付）。注意：未发布的公开端口返回 404 纯文本
 * （实测 "This URL is not published."），daemon 本身对 /api/chat 永不返回 404，
 * 故 404 也归入"没通"，不按 daemon verdict 处理。
 */
async function sendDirectChat(
  direct: DirectTarget,
  account: string,
  text: string,
  clientMsgId: string,
  traceId: string,
  callbacks: SendLiveCallbacks | undefined,
  opts: SendLiveOpts | undefined,
  fetchFn: typeof fetch,
): Promise<boolean> {
  const ctrl = new AbortController();
  const connectTimer = setTimeout(() => ctrl.abort(), opts?.connectTimeoutMs ?? 10_000);
  let res: Response;
  try {
    res = await fetchFn(`${direct.base}/api/chat`, {
      method: "POST",
      credentials: "omit",
      signal: ctrl.signal,
      headers: {
        "Content-Type": "application/json",
        Authorization: `Bearer ${direct.token}`,
        "X-Trace-Id": traceId,
      },
      body: JSON.stringify({
        machine_id: account,
        text,
        interrupt: callbacks?.interrupt !== false,
        client_msg_id: clientMsgId,
        trace_id: traceId,
      }),
    });
  } catch (err) {
    clearTimeout(connectTimer);
    warnDirectOnce(account, "chat", err);
    reportDirectFailure(account);
    return true;
  }
  clearTimeout(connectTimer);

  if (res.status === 409) {
    // 去重：同一 client_msg_id 已发过——不是错误，带回已记录的回执并走回填（§2.2.1）
    let outcome: { dom_msg_id?: string; seq?: number } = {};
    try {
      const d = (await res.json()) as { outcome?: { dom_msg_id?: string; seq?: number } };
      outcome = d?.outcome ?? {};
    } catch {
      /* 无 outcome 也当已发送处理 */
    }
    clearDirectWarn(account);
    reportDirectSuccess(account);
    callbacks?.onAlreadySent?.({ dom_msg_id: outcome.dom_msg_id, seq: outcome.seq, client_msg_id: clientMsgId });
    return false;
  }
  if (!res.ok) {
    // 非 200：可能是边缘网关（未发布端口 404 / 502 等），也可能是 daemon verdict
    // （423 锁定等）；统一回退后端——后端打同一 daemon，verdict 原样回来，不丢信息。
    warnDirectOnce(account, "chat", `HTTP ${res.status}`);
    reportDirectFailure(account);
    return true;
  }
  if (!res.body) {
    callbacks?.onUnknown?.("");
    return false;
  }
  clearDirectWarn(account);
  reportDirectSuccess(account);
  await consumeStream(res, clientMsgId, callbacks ?? {}, opts?.watchdogMs ?? 60_000);
  return false;
}

/**
 * 发送输入并建立直通流式通道
 */
export async function sendLiveInput(
  account = "agent-alpha",
  text: string,
  callbacks?: SendLiveCallbacks,
  opts?: SendLiveOpts
): Promise<void> {
  const { root, fetchFn } = resolveEnv(opts);
  if (!fetchFn) return;
  const url = `${root}/v1/dispatch/live/${encodeURIComponent(account)}/input`;
  const csrf = getCsrf();
  const clientMsgId = callbacks?.client_msg_id ?? `live-u-${Date.now()}-${Math.random().toString(36).slice(2, 6)}`;
  const traceId = callbacks?.trace_id ?? makeTraceId();

  const payload = {
    text,
    interrupt: callbacks?.interrupt !== false,
    client_msg_id: clientMsgId,
    trace_id: traceId,
    ...(callbacks?.attachments?.length ? { attachments: callbacks.attachments } : {}),
  };

  // 直连优先（附件除外：file id 需网关解析成服务器路径，直连发不出去；
  // 注入 fetchFn 的测试走后端路径）：直连没通则回退后端网关。
  if (!opts?.fetchFn && !callbacks?.attachments?.length) {
    const direct = await directFor(account);
    if (direct) {
      const fellBack = await sendDirectChat(direct, account, text, clientMsgId, traceId, callbacks, opts, fetchFn);
      if (!fellBack) return;
    }
  }

  // 连接阶段 10s 超时（冻结 §2.2.2）：只管建连，响应头一到就撤掉，流阶段由看门狗管
  const ctrl = new AbortController();
  const connectTimer = setTimeout(() => ctrl.abort(), opts?.connectTimeoutMs ?? 10_000);
  let res: Response;
  try {
    res = await fetchFn(url, {
      method: "POST",
      credentials: "same-origin",
      signal: ctrl.signal,
      headers: {
        "Content-Type": "application/json",
        "X-Trace-Id": traceId,
        ...(csrf ? { "X-WB-CSRF": csrf } : {}),
      },
      body: JSON.stringify(payload),
    });
  } catch (err) {
    clearTimeout(connectTimer);
    const aborted = (err as Error)?.name === "AbortError";
    // 建连失败：消息是否发出未知（网关可能已受理）→ 非终结，走恢复流程
    callbacks?.onError?.(aborted ? "connect timeout" : String(err), { code: aborted ? "connect_timeout" : "network", terminal: false });
    return;
  }
  clearTimeout(connectTimer);

  if (!res.ok) {
    if (res.status === 409) {
      // 去重：同一 client_msg_id 已发过——不是错误，带回已记录的回执并走回填（§2.2.1）
      let outcome: { dom_msg_id?: string; seq?: number } = {};
      try {
        const d = (await res.json()) as { outcome?: { dom_msg_id?: string; seq?: number } };
        outcome = d?.outcome ?? {};
      } catch {
        /* 无 outcome 也当已发送处理 */
      }
      callbacks?.onAlreadySent?.({ dom_msg_id: outcome.dom_msg_id, seq: outcome.seq, client_msg_id: clientMsgId });
      return;
    }
    // 网关在 daemon 建连失败前就返回非 200：消息没发到 daemon，可直接重试
    callbacks?.onError?.(`Server responded with ${res.status}`, { code: `http_${res.status}`, terminal: true });
    return;
  }

  if (!res.body) {
    callbacks?.onUnknown?.("");
    return;
  }
  await consumeStream(res, clientMsgId, callbacks ?? {}, opts?.watchdogMs ?? 60_000);
}

/** 轮次状态（冻结 §2.3.2；网关代理路由 /live/:acct/chat/:cid，需 lane (b) 落地，404 时退回历史轮询）。 */
export interface TurnState {
  client_msg_id: string;
  machine_id: string;
  trace_id?: string;
  state: "queued" | "typing" | "streaming" | "done" | "error" | "interrupted";
  text: string;
  buttons?: string[];
  images?: string[];
  files?: string[];
  dom_msg_id?: string | null;
  reply_seq?: number | null;
  seq?: number | null;
  error?: { code?: string; message?: string } | null;
  truncated?: boolean;
  started_at?: number;
  updated_at?: number;
}

export type TurnStateResult =
  | { ok: true; turn: TurnState }
  | { ok: false; status?: number; error: string };

/** 「这条到底怎么样了」的唯一查询（§2.6.3 第一步）。5s 超时；404 = pre-v2 发送或守护进程重启丢了内存态。 */
export async function getTurnState(
  account: string,
  clientMsgId: string,
  opts?: LivePipeEnv & { timeoutMs?: number },
): Promise<TurnStateResult> {
  const { root, fetchFn } = resolveEnv(opts);
  if (!fetchFn) return { ok: false, error: "no fetch" };
  // 直连优先：GET {base}/api/chat/{cid}；没通则回退后端（同一 daemon，verdict 一致）。
  if (!opts?.fetchFn) {
    const direct = await directFor(account);
    if (direct) {
      const dRes = await getDirectTurnState(direct, account, clientMsgId, opts?.timeoutMs ?? 5000, fetchFn);
      if (dRes !== null) return dRes;
    }
  }
  const url = `${root}/v1/dispatch/live/${encodeURIComponent(account)}/chat/${encodeURIComponent(clientMsgId)}`;
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), opts?.timeoutMs ?? 5000);
  try {
    const res = await fetchFn(url, {
      credentials: "same-origin",
      signal: ctrl.signal,
      headers: { Accept: "application/json" },
    });
    if (!res.ok) {
      let detail = "";
      try {
        const d = (await res.json()) as { detail?: string };
        detail = d?.detail ?? "";
      } catch {
        /* ignore */
      }
      return { ok: false, status: res.status, error: detail || `HTTP ${res.status}` };
    }
    const d = (await res.json()) as TurnState;
    return { ok: true, turn: d };
  } catch (err) {
    return { ok: false, error: String(err) };
  } finally {
    clearTimeout(timer);
  }
}

/**
 * 直连查轮次状态：GET {base}/api/chat/{cid}。返回 null = 直连没通（网络/超时/
 * 非 200），调用方回退后端网关；200 才算 verdict（含 404 未知 cid——后端打同一
 * daemon，verdict 一致，只是多一跳）。
 */
async function getDirectTurnState(
  direct: DirectTarget,
  account: string,
  clientMsgId: string,
  timeoutMs: number,
  fetchFn: typeof fetch,
): Promise<TurnStateResult | null> {
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), timeoutMs);
  try {
    const res = await fetchFn(
      `${direct.base}/api/chat/${encodeURIComponent(clientMsgId)}?machine_id=${encodeURIComponent(account)}`,
      {
        credentials: "omit",
        signal: ctrl.signal,
        headers: { Accept: "application/json", Authorization: `Bearer ${direct.token}` },
      },
    );
    if (!res.ok) {
      if (res.status !== 404) reportDirectFailure(account);
      return null;
    }
    const d = (await res.json()) as TurnState;
    clearDirectWarn(account);
    reportDirectSuccess(account);
    return { ok: true, turn: d };
  } catch (err) {
    warnDirectOnce(account, "turn-state", err);
    reportDirectFailure(account);
    return null;
  } finally {
    clearTimeout(timer);
  }
}

/**
 * 直连重连在途轮次的流：GET {base}/api/chat/stream/{cid}（daemon 原生重连接口，
 * 与网关 /live/:acct/chat/:cid/stream 对应）。返回 true = 直连没通，调用方回退
 * 后端；返回 false = 已处理（流已消费或无 body 已交付 onUnknown）。
 */
async function resumeDirectStream(
  direct: DirectTarget,
  account: string,
  clientMsgId: string,
  callbacks: StreamCallbacks | undefined,
  opts: SendLiveOpts | undefined,
  fetchFn: typeof fetch,
): Promise<boolean> {
  const ctrl = new AbortController();
  const connectTimer = setTimeout(() => ctrl.abort(), opts?.connectTimeoutMs ?? 10_000);
  let res: Response;
  try {
    res = await fetchFn(
      `${direct.base}/api/chat/stream/${encodeURIComponent(clientMsgId)}?machine_id=${encodeURIComponent(account)}`,
      {
        credentials: "omit",
        signal: ctrl.signal,
        headers: { Accept: "text/event-stream", Authorization: `Bearer ${direct.token}` },
      },
    );
  } catch (err) {
    clearTimeout(connectTimer);
    warnDirectOnce(account, "resume", err);
    reportDirectFailure(account);
    return true;
  }
  clearTimeout(connectTimer);
  // 非 200（含未知 cid 的 404）：回退后端，后端打同一 daemon，verdict 一致。
  if (!res.ok) {
    if (res.status !== 404) reportDirectFailure(account);
    return true;
  }
  if (!res.body) {
    callbacks?.onUnknown?.("", { code: "turn_unknown" });
    return false;
  }
  clearDirectWarn(account);
  reportDirectSuccess(account);
  await consumeStream(res, clientMsgId, callbacks ?? {}, opts?.watchdogMs ?? 60_000);
  return false;
}

/**
 * 重连在途轮次的流（§2.3.3）：只在轮次仍 active 时有效；首事件 resumed 带 text_so_far（替换本地正文）。
 * 404/失败 → onUnknown，调用方退回历史轮询。
 */
export async function resumeLiveInput(
  account: string,
  clientMsgId: string,
  callbacks?: StreamCallbacks,
  opts?: SendLiveOpts,
): Promise<void> {
  const { root, fetchFn } = resolveEnv(opts);
  if (!fetchFn) return;
  // 直连优先：GET {base}/api/chat/stream/{cid}；没通则回退后端网关。
  if (!opts?.fetchFn) {
    const direct = await directFor(account);
    if (direct) {
      const fellBack = await resumeDirectStream(direct, account, clientMsgId, callbacks, opts, fetchFn);
      if (!fellBack) return;
    }
  }
  const url = `${root}/v1/dispatch/live/${encodeURIComponent(account)}/chat/${encodeURIComponent(clientMsgId)}/stream`;
  const ctrl = new AbortController();
  const connectTimer = setTimeout(() => ctrl.abort(), opts?.connectTimeoutMs ?? 10_000);
  let res: Response;
  try {
    res = await fetchFn(url, {
      credentials: "same-origin",
      signal: ctrl.signal,
      headers: { Accept: "text/event-stream" },
    });
  } catch (err) {
    clearTimeout(connectTimer);
    callbacks?.onError?.(String(err), { code: "network", terminal: false });
    return;
  }
  clearTimeout(connectTimer);
  if (!res.ok) {
    callbacks?.onUnknown?.("", { code: res.status === 404 ? "turn_unknown" : `http_${res.status}` });
    return;
  }
  if (!res.body) {
    callbacks?.onUnknown?.("");
    return;
  }
  await consumeStream(res, clientMsgId, callbacks ?? {}, opts?.watchdogMs ?? 60_000);
}

export interface UnknownResolution {
  outcome: "done" | "failed" | "interrupted" | "active" | "unknown";
  turn?: TurnState;
  /** 历史轮询已确认用户消息在 DOM 里（outcome=unknown 时仍可能为 true：发送已确认，回复待轮询） */
  userConfirmed?: boolean;
  /** 历史轮询已看到该轮次的非空回复 */
  replySeen?: boolean;
  /** 第 2 步拉到的历史（调用方用它 merge 回填） */
  history?: LiveMessage[];
}

/**
 * unknown 恢复流程（§2.3.3，面板唯一需要的恢复逻辑）：
 * 1) turn-state 最多 3 次（退避 1s/2s/4s）：终结态 → 结论；active → 重连；404 → 直接第 2 步；
 * 2) 历史轮询：用户消息在 DOM 里 = 发送已确认；其后有非空回复 = done-by-backfill；
 * 否则保持 unknown（调用方给「重新检查」+「重试」按钮）。
 */
export async function resolveUnknownTurn(
  account: string,
  clientMsgId: string,
  opts?: LivePipeEnv & { delaysMs?: number[]; sleep?: (ms: number) => Promise<void> },
): Promise<UnknownResolution> {
  const delays = opts?.delaysMs ?? [1000, 2000, 4000];
  const sleep = opts?.sleep ?? ((ms: number) => new Promise<void>((r) => setTimeout(r, ms)));
  for (let attempt = 0; attempt < 3; attempt++) {
    const r = await getTurnState(account, clientMsgId, opts);
    if (r.ok) {
      const st = r.turn.state;
      if (st === "done") return { outcome: "done", turn: r.turn };
      if (st === "error") return { outcome: "failed", turn: r.turn };
      if (st === "interrupted") return { outcome: "interrupted", turn: r.turn };
      return { outcome: "active", turn: r.turn };
    }
    if (r.status === 404) break;
    if (attempt < 2) await sleep(delays[attempt] ?? 1000);
  }
  const hist = await fetchLiveHistory(account, opts);
  if (!hist.ok) return { outcome: "unknown" };
  const uIdx = hist.findIndex((m) => m.role === "user" && m.client_msg_id === clientMsgId);
  if (uIdx < 0) return { outcome: "unknown", history: hist };
  const replySeen = hist.slice(uIdx + 1).some(
    (m) => m.role === "assistant" && !!((m.text || "").trim() || m.buttons?.length || m.images?.length || m.files?.length),
  );
  if (replySeen) return { outcome: "done", userConfirmed: true, replySeen: true, history: hist };
  return { outcome: "unknown", userConfirmed: true, replySeen: false, history: hist };
}

export interface LiveClickResult {
  ok: boolean;
  /** 后端业务状态码：504 对方忙/超时，404 没找到按钮，500 执行出错，502 守护进程无响应 */
  status?: number;
  /** 后端给出的具体原因（detail），用于直接展示给用户 */
  error?: string;
  /** v2 点击核验（§2.2.4）：true=DOM 里确认到了用户气泡；false=没确认到；null=审批按钮（不产生气泡）；缺失=旧网关 */
  verified?: boolean | null;
  /** v2：审批按钮（不走气泡核验、不走消息发送兜底） */
  approval_button?: boolean;
  /** v2：网关已把按钮文案当消息发出兜底（fallback:"send"） */
  fallback?: string;
  dom_msg_id?: string | null;
}

/**
 * 透传按钮点击至无头浏览器页面；失败时带回状态码与具体原因，不再只回一个 false
 * v2：50s 超时（网关 45s + 5s 余量，冻结 §2.2.2）；透传 verified / fallback 字段。
 */
export async function clickLiveButton(
  account = "agent-alpha",
  text: string,
  clientMsgId?: string,
  opts?: LivePipeEnv & { timeoutMs?: number },
): Promise<LiveClickResult> {
  const { root, fetchFn } = resolveEnv(opts);
  if (!fetchFn) return { ok: false, error: "当前环境不支持透传点击" };
  const url = `${root}/v1/dispatch/live/${encodeURIComponent(account)}/click`;
  const csrf = getCsrf();
  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), opts?.timeoutMs ?? 50_000);
  try {
    const res = await fetchFn(url, {
      method: "POST",
      credentials: "same-origin",
      signal: ctrl.signal,
      headers: {
        "Content-Type": "application/json",
        ...(csrf ? { "X-WB-CSRF": csrf } : {}),
      },
      body: JSON.stringify({ machine_id: account, text, client_msg_id: clientMsgId }),
    });
    let data: { ok?: boolean; error?: string; detail?: string; status?: number; verified?: boolean | null; approval_button?: boolean; fallback?: string; dom_msg_id?: string | null } | null = null;
    try {
      data = await res.json();
    } catch {
      data = null;
    }
    if (data?.ok) {
      const v = data.verified;
      return {
        ok: true,
        verified: v === null || typeof v === "boolean" ? v : undefined,
        approval_button: data.approval_button ?? undefined,
        fallback: data.fallback ?? undefined,
        dom_msg_id: data.dom_msg_id ?? undefined,
      };
    }
    return {
      ok: false,
      status: data?.status ?? res.status,
      error: data?.error || data?.detail || undefined,
    };
  } catch (err) {
    console.warn("clickLiveButton failed:", err);
    return { ok: false, error: (err as Error)?.name === "AbortError" ? "点击超时" : String(err) };
  } finally {
    clearTimeout(timer);
  }
}

export const liveMsgsCache = new Map<string, LiveMessage[]>();
export const liveVersionCache = new Map<string, string>();
/** v2：每台机器最新见到的 seq（A2 提供后轮询改走 since_seq；旧 daemon 下恒为空） */
export const liveSeqCache = new Map<string, number>();

/** live 消息缓存新鲜度（双渲染修复，2026-11-17）：挂载时只用 30 秒内写入的快照；
 * 过期快照不直接渲染，改显示骨架等首轮询——先刷旧内容再整体覆盖是用户报的
 * 「刷两次」。30 秒取舍：daemon 自身缓存最多 15 秒陈旧，30 秒 TTL 内的快照
 * 至多约 45 秒旧，且首轮询仍会用 diff 合并刷新（无整列替换）；超过 30 秒
 * （用户有一阵没看这台机器）则宁可骨架等 0.3–1.5 秒，也不先给错内容。
 * 不选「首屏一律等首轮询」：快速切机器（几秒内回来）的 0ms 瞬间展示是
 * 预取设计的目标，全量等首轮询会把每次切机器都变成 0.3–1.5 秒骨架。 */
export const LIVE_CACHE_TTL_MS = 30_000;
/** 每台机器 liveMsgsCache 的写入时刻（与 liveMsgsCache 同步维护；测试可注入 now）。 */
export const liveMsgsCacheAt = new Map<string, number>();

/** 写 live 消息缓存（同时盖写入时刻）。所有写入点必须走这里，禁止直接 .set。 */
export function setLiveMsgsCache(mid: string, msgs: LiveMessage[], now = Date.now()): void {
  liveMsgsCache.set(mid, msgs);
  liveMsgsCacheAt.set(mid, now);
}

/** 刷新缓存写入时刻（内容未变但已确认新鲜时用：changed:false 的轮询 / 预取命中）。 */
export function touchLiveMsgsCache(mid: string, now = Date.now()): void {
  if (liveMsgsCache.has(mid)) liveMsgsCacheAt.set(mid, now);
}

/** 只返回新鲜快照（30 秒内写入）；过期或无缓存返回 undefined（调用方显示骨架等首轮询）。 */
export function getFreshLiveMsgs(mid: string, now = Date.now()): LiveMessage[] | undefined {
  const at = liveMsgsCacheAt.get(mid);
  if (at === undefined) return undefined;
  if (now - at > LIVE_CACHE_TTL_MS) return undefined;
  return liveMsgsCache.get(mid);
}

export const PENDING_CONFIRM_MS = 30_000;

const isLocalId = (id: string) => id.startsWith("live-u-") || id.startsWith("live-a-");

/** provisional 的轮次 cid：优先 client_msg_id 字段，退回从 prov-<cid> 的 id 里取。 */
function provisionalCid(m: LiveMessage): string | undefined {
  if (m.client_msg_id) return m.client_msg_id;
  return m.id.startsWith("prov-") ? m.id.slice("prov-".length) : undefined;
}

/** 同 seq 只留最后一个（后到的更新）；seq 缺失的消息原样保留。 */
function dedupeBySeq(msgs: LiveMessage[]): LiveMessage[] {
  const seen = new Set<number>();
  const out: LiveMessage[] = [];
  for (let i = msgs.length - 1; i >= 0; i--) {
    const m = msgs[i]!;
    if (m.seq !== undefined && m.seq !== null) {
      if (seen.has(m.seq)) continue;
      seen.add(m.seq);
    }
    out.push(m);
  }
  return out.reverse();
}

/** æ id å»éï¼ä¿çé¦æ¬¡åºç°ï¼ï¼æ  seq çæ§ daemon ä¸ dedupeBySeq æ¯ç©ºæä½ï¼
 * åä¸æ¡æ¶æ¯å¨ incoming éåºç°ä¸¤æ¬¡ï¼æµ + åå²åä¸æ¬¡ï¼æ DOM æåéå¤ï¼
 * æ¶é å®ååºï¼æ seq æ¶ä¸ dedupeBySeq äºè¡¥ãid æ¯æ¶æ¯çå¯ä¸èº«ä»½ï¼åä¸ id
 * åºç°ä¸¤æ¬¡å³åä¸æ¡æ¶æ¯ï¼ä¿çé¦æ¬¡åºç°ä»¥ä¿ä½åå§é¡ºåºã */
function dedupeById(msgs: LiveMessage[]): LiveMessage[] {
  const seen = new Set<string>();
  const out: LiveMessage[] = [];
  for (const m of msgs) {
    if (m.id) {
      if (seen.has(m.id)) continue;
      seen.add(m.id);
    }
    out.push(m);
  }
  return out;
}

/** 用户消息文本归一化：去前缀、去「未确认送达」徽标、压缩空白 */
export function normUserText(t?: string | null): string {
  return (t || "")
    .replace(/^(你|用户消息|我)[：:]\s*/, "")
    .replace(/未确认送达\s*$/, "")
    .replace(/[\u{1F000}-\u{1FAFF}\u2600-\u27BF\uFE0F\u200D]/gu, "")
    .replace(/\s+/g, " ")
    .trim()
    .slice(0, 120);
}

/** 超过确认时限仍未在网页出现的本地乐观消息标成 unconfirmed；无变化时返回原数组 */
export function expirePendingLive(prev: LiveMessage[], now = Date.now()): LiveMessage[] {
  let changed = false;
  const next = prev.map((m) => {
    if (m.role === "user" && m.id.startsWith("live-u-") && (!m.delivery || m.delivery === "unknown") && m.sent_at != null && now - m.sent_at > PENDING_CONFIRM_MS) {
      changed = true;
      return { ...m, delivery: "unconfirmed" as const };
    }
    return m;
  });
  return changed ? next : prev;
}

/**
 * 合并网页真实消息（单一真相源）与本地乐观消息。
 * 确认规则：1) client_msg_id 相等；2) 对方无 client_msg_id、此前从未出现过（不是旧消息）、未被别的乐观消息占用、
 * 且归一化文本完全相等。不再做子串匹配：旧的「好」不能确认新的「好」，空文本永远不匹配。
 * v2：incoming 带 seq 时按 seq 去重；provisional（prov-<cid>）接管对应轮次的乐观 assistant 占位，
 * 且其存在即证明对应用户消息已送达。
 */
export function mergeLiveMessages(prev: LiveMessage[], incoming: LiveMessage[], now = Date.now(), opts?: { delta?: boolean; generating?: boolean }): LiveMessage[] {
  if (!incoming || incoming.length === 0) return prev || [];
  if (!prev || prev.length === 0) return incoming;
  if (opts?.delta) return mergeDelta(prev, incoming, now);
  return mergeFull(prev, incoming, now, opts?.generating);
}

/**
 * 终结标记透传（D2 修复，E2E 1117-050244）：interrupted / truncated 是客户端
 * 只有从 SSE 终结事件才知道的轮次状态，历史接口（DOM）永远不带这两个字段。
 * 不透传时，打断后的 +500ms 历史重载（onInterrupted）/ done 后的 +800ms 重载
 * （onDone）会把标记洗掉，「已打断」备注只能闪一轮轮询。以下三种对应关系
 * 按可信度依次匹配：1) 同 id（上一轮已带标记的正式消息再次轮询回来）；
 * 2) 同 client_msg_id（带 cid 的 provisional / 合成气泡）；
 * 3) 位置：该轮次用户消息之后、下一条用户消息之前的第一条 assistant 回复
 * （DOM 回复不带 cid，只能按位置定位；cid 唯一，故不会串到别的轮次）。
 * interrupted / truncated 都是终结态，不会再翻转，故用 OR 合并。
 * 注意：调用方必须在按 seq 排序前调用——排序会把无 seq 的乐观用户消息
 * 排到回复之后，位置匹配就失效了。
 */
function carryTerminalFlags(prev: LiveMessage[], out: LiveMessage[]): LiveMessage[] {
  const byId = new Map<string, { interrupted?: boolean; truncated?: boolean }>();
  const byCid = new Map<string, { interrupted?: boolean; truncated?: boolean }>();
  for (const m of prev) {
    if (m.role !== "assistant" || (!m.interrupted && !m.truncated)) continue;
    byId.set(m.id, { interrupted: m.interrupted, truncated: m.truncated });
    if (m.client_msg_id) byCid.set(m.client_msg_id, { interrupted: m.interrupted, truncated: m.truncated });
  }
  if (byId.size === 0 && byCid.size === 0) return out;
  // 位置匹配：cid → 其用户消息在 out 中的下标
  const userIdxByCid = new Map<string, number>();
  out.forEach((m, i) => {
    if (m.role === "user" && m.client_msg_id && byCid.has(m.client_msg_id) && !userIdxByCid.has(m.client_msg_id)) {
      userIdxByCid.set(m.client_msg_id, i);
    }
  });
  // cid → 其回复在 out 中的下标（用户消息之后、下一条用户消息之前的第一条 assistant）
  const replyIdxByCid = new Map<string, number>();
  for (const cid of byCid.keys()) {
    const ui = userIdxByCid.get(cid);
    if (ui === undefined) continue;
    for (let i = ui + 1; i < out.length; i++) {
      const m = out[i]!;
      if (m.role === "user") break;
      if (m.role === "assistant") {
        replyIdxByCid.set(cid, i);
        break;
      }
    }
  }
  let changed = false;
  const next = out.map((m, i) => {
    if (m.role !== "assistant") return m;
    let flags = byId.get(m.id);
    if (!flags && m.client_msg_id) flags = byCid.get(m.client_msg_id);
    if (!flags) {
      for (const [cid, f] of byCid) {
        if (replyIdxByCid.get(cid) === i) {
          flags = f;
          break;
        }
      }
    }
    if (!flags) return m;
    if ((flags.interrupted && !m.interrupted) || (flags.truncated && !m.truncated)) {
      changed = true;
      return { ...m, ...(flags.interrupted ? { interrupted: true } : {}), ...(flags.truncated ? { truncated: true } : {}) };
    }
    return m;
  });
  return changed ? next : out;
}

/** 挂起的 interrupted 标志（P0-1，E2E 1117-090213）：onInterrupted 在目标气泡尚不存在（ai=-1）时记入，待正式回复进列表后补标。 */
export interface PendingInterrupted {
  clientMsgId: string;
  partial: string;
  at: number;
}

/** 挂起标志存活上限：超过则认为该轮次的回复不会再来，直接丢弃（避免误标后来的轮次）。 */
export const PENDING_INTERRUPTED_TTL_MS = 30_000;

/**
 * 按轮次位置找本轮用户消息之后、下一条用户消息之前的第一条 assistant
 * （与 carryTerminalFlags 第三级同构；匹配键是用户消息的 cid，目标正式回复本身无 cid）。
 * 找不到用户消息、或用户之后没有 assistant（截断于下一条用户消息）时返回 -1。
 */
export function findTurnAssistantIndex(msgs: LiveMessage[], clientMsgId: string): number {
  const ui = msgs.findIndex((m) => m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId));
  if (ui < 0) return -1;
  for (let j = ui + 1; j < msgs.length; j++) {
    const m = msgs[j]!;
    if (m.role === "user") return -1;
    if (m.role === "assistant") return j;
  }
  return -1;
}

/**
 * 补标挂起的 interrupted 标志（纯函数）。返回 { msgs, done }：
 * done=true 表示该挂起项已终结（已补标、目标已被别的路径标过、或已超时），
 * 调用方应清除 ref；done=false 表示目标仍未出现，保留 ref 待下次合并。
 * 正文只延长不缩短（与 onInterrupted 的正式回复分支同规则）。
 */
export function applyPendingInterrupted(
  msgs: LiveMessage[],
  pending: PendingInterrupted | null | undefined,
  now = Date.now(),
): { msgs: LiveMessage[]; done: boolean } {
  if (!pending) return { msgs, done: false };
  if (now - pending.at > PENDING_INTERRUPTED_TTL_MS) return { msgs, done: true };
  const ai = findTurnAssistantIndex(msgs, pending.clientMsgId);
  if (ai < 0) return { msgs, done: false };
  const m = msgs[ai]!;
  if (m.interrupted) return { msgs, done: true };
  const cur = m.text ?? "";
  const next = msgs.map((x, j) =>
    j === ai ? { ...x, interrupted: true, text: cur.length >= pending.partial.length ? cur : pending.partial } : x,
  );
  return { msgs: next, done: true };
}

/**
 * 按 cid 找本轮用户消息（乐观 `live-u-<cid>` 或已确认的正式消息；正式消息的
 * id 是 DOM id，只能按 client_msg_id 认）。与 findTurnAssistantIndex 的用户
 * 查找同构（同一规则的两处实现：助手定位用它找用户，unknown 标记用它找用户本身）。
 * assistant 消息即使带同名 client_msg_id（provisional）也不匹配——role 门控。
 */
export function findTurnUserIndex(msgs: LiveMessage[], clientMsgId: string): number {
  return msgs.findIndex((m) => m.role === "user" && (m.client_msg_id === clientMsgId || m.id === clientMsgId));
}

/** 挂起的 unknown 标志（注入门禁，E2E 1117-110337）：handleUnknown 标 unknown 时记入，
 * 下一次合并时补标——轮询合并会用 history 里的正式消息（无 send_state）替换掉
 * 已标 unknown 的用户消息，挂起标志是唯一的跨合并存活手段；目标尚不在列表里
 * 时同样挂起，待其出现后补标。 */
export interface PendingUnknown {
  clientMsgId: string;
  at: number;
}

/** 挂起 unknown 标志存活上限（与 PENDING_INTERRUPTED_TTL_MS 同值）。 */
export const PENDING_UNKNOWN_TTL_MS = 30_000;

/**
 * 补标挂起的 unknown 标志（纯函数）。返回 { msgs, done }：
 * done=true 表示该挂起项已终结（已补标、目标已有确定状态、或已超时），
 * 调用方应清除 ref；done=false 表示目标仍未出现，保留 ref 待下次合并。
 * 只有 send_state 为空或 "sending" 时才补标——其余状态（sent/failed/done/
 * interrupted/generating/unknown）都是确定信息，绝不覆盖。只改
 * send_state/unknown_exhausted，从不碰正文。
 */
export function applyPendingUnknown(
  msgs: LiveMessage[],
  pending: PendingUnknown | null | undefined,
  now = Date.now(),
): { msgs: LiveMessage[]; done: boolean } {
  if (!pending) return { msgs, done: false };
  if (now - pending.at > PENDING_UNKNOWN_TTL_MS) return { msgs, done: true };
  const ui = findTurnUserIndex(msgs, pending.clientMsgId);
  if (ui < 0) return { msgs, done: false };
  const m = msgs[ui]!;
  // 已定多的终结态（sent/failed 等）：结局已定，挂起标志作废——不清会把
  // 已定多的状态重新标回 unknown。
  if (m.send_state !== undefined && m.send_state !== "sending" && m.send_state !== "unknown") {
    return { msgs, done: true };
  }
  if (m.send_state === "unknown") {
    // unknown_exhausted=true 也是终结态（恢复流程已放弃确认）；否则标志已在，
    // 不动，但 ref 继续留着——send_state 没有 interrupted 那样的 carry 机制，
    // 下一次合并仍会把它洗掉，必须每轮补标直到结局定多（handleUnknown 清除）。
    return { msgs, done: m.unknown_exhausted === true };
  }
  const next = msgs.map((x, j) =>
    j === ui ? { ...x, send_state: "unknown" as const, unknown_exhausted: false } : x,
  );
  // 补标后 ref 不终结：下一次合并还会洗掉，需继续保护直到结局定多。
  return { msgs: next, done: false };
}

/** 滚动锚点（双渲染修复）：未贴底时，合并前记下视口内最后一条可见行。 */
export interface ScrollAnchor {
  /** 行 key（data-row-key，与 vrows 的 key 一致） */
  key: string;
  /** 该行顶部相对滚动容器视口顶部的偏移（px，getBoundingClientRect 差值） */
  offset: number;
}

/**
 * 在滚动容器里找视口内最后一条可见行（top 在视口底边之上）。返回 null 表示
 * 容器内没有任何带 data-row-key 的行（调用方退回现有行为，不做锚定）。
 * 注意：top 用 getBoundingClientRect（相对视口），与容器 rect 相减得到相对偏移，
 * 不依赖 offsetParent（虚拟列表的绝对定位行与普通流行的 offsetParent 不同）。
 */
export function pickScrollAnchor(container: HTMLElement): ScrollAnchor | null {
  const viewTop = container.getBoundingClientRect().top;
  const viewBottom = viewTop + container.clientHeight;
  const rows = container.querySelectorAll("[data-row-key]");
  let anchor: ScrollAnchor | null = null;
  rows.forEach((r) => {
    const top = (r as HTMLElement).getBoundingClientRect().top;
    if (top < viewBottom) {
      anchor = { key: (r as HTMLElement).dataset.rowKey ?? "", offset: top - viewTop };
    }
  });
  return anchor;
}

/**
 * 合并后把锚点行放回原位：返回应加到 scrollTop 上的修正量（px）。
 * 锚点行已消失（滑出 50 条尾窗）时返回 null（调用方不做任何滚动调整）。
 * 按 dataset 逐个比对，不用属性选择器（行 key 可能含引号等特殊字符）。
 */
export function anchorScrollDelta(container: HTMLElement, anchor: ScrollAnchor): number | null {
  const rows = container.querySelectorAll("[data-row-key]");
  let row: HTMLElement | null = null;
  rows.forEach((r) => {
    if ((r as HTMLElement).dataset.rowKey === anchor.key) row = r as HTMLElement;
  });
  if (!row) return null;
  const viewTop = container.getBoundingClientRect().top;
  const cur = (row as HTMLElement).getBoundingClientRect().top - viewTop;
  return cur - anchor.offset;
}

function sameStrArr(a?: string[], b?: string[]): boolean {
  const x = a ?? [];
  const y = b ?? [];
  if (x.length !== y.length) return false;
  for (let i = 0; i < x.length; i++) if (x[i] !== y[i]) return false;
  return true;
}

/**
 * 两条消息的服务端内容是否相同（diff 合并的复用判定）。只比服务端字段：
 * role/text/buttons/images/files/client_msg_id/seq/provisional/dom_msg_id。
 * 故意不比：timestamp（daemon 可能每次重算，显示用创建时间，不应触发重建）、
 * 客户端字段 send_state/send_error/delivery/interrupted/truncated/
 * unknown_exhausted/trace_id/sent_at（incoming 正式消息不带它们；复用旧对象
 * 时这些字段自然保留——这正是 diff 合并相对整体替换的改进：send_state 不再
 * 被每轮合并洗掉，pending ref 从「每轮必须补标」退为「目标晚到时兜底」）。
 */
export function sameLiveContent(a: LiveMessage, b: LiveMessage): boolean {
  return a.role === b.role
    && a.text === b.text
    && sameStrArr(a.buttons, b.buttons)
    && sameStrArr(a.images, b.images)
    && sameStrArr(a.files, b.files)
    && a.client_msg_id === b.client_msg_id
    && a.seq === b.seq
    && a.provisional === b.provisional
    && a.dom_msg_id === b.dom_msg_id;
}

/**
 * 全量合并：incoming 是完整尾窗（50 条），prev 里不在 incoming 的非乐观消息
 * 全部丢弃（滑出尾窗）。双渲染修复：按 id 增量 diff——未变消息复用 prev 对象
 * （保对象身份与客户端字段），只追加/更新变化的消息，新消息以追加呈现而非
 * 整列重建；乐观确认规则、provisional 接管、P1-1 占位保留与旧版完全一致。
 */
function mergeFull(prev: LiveMessage[], incoming: LiveMessage[], now: number, generating?: boolean): LiveMessage[] {
  const list = dedupeById(dedupeBySeq(incoming));
  const known = new Set(prev.filter((m) => !isLocalId(m.id)).map((m) => m.id));
  const pendingUsers = prev.filter((m) => m.role === "user" && m.id.startsWith("live-u-"));
  const pendingAssts = prev.filter((m) => m.role === "assistant" && m.id.startsWith("live-a-"));
  const provCids = new Set(
    list.filter((m) => m.provisional).map((m) => provisionalCid(m)).filter((c): c is string => !!c),
  );

  const claimed = new Set<string>();
  const matchedIdx = new Map<string, number>();
  for (const pu of pendingUsers) {
    const cid = pu.client_msg_id || pu.id;
    let idx = list.findIndex((im) => im.role === "user" && !!im.client_msg_id && im.client_msg_id === cid);
    if (idx < 0) {
      const np = normUserText(pu.text);
      // failed 是终结态：发送路径已判定未送达，文本相同不足以证明送达
      // （可能是旧消息重文）；只有 cid 匹配（daemon 回执）才能确认。
      // 否则失败气泡会被旧消息“认领”而静默消失，重试按钮也没了。
      if (np && pu.send_state !== "failed") {
        idx = list.findIndex(
          (im) => im.role === "user" && !im.client_msg_id && !known.has(im.id) && !claimed.has(im.id) && normUserText(im.text) === np
        );
      }
    }
    if (idx >= 0) {
      claimed.add(list[idx]!.id);
      matchedIdx.set(pu.id, idx);
    }
  }

  // 增量 diff（双渲染修复）：同 id 且服务端内容未变的消息复用 prev 的对象——
  // React + liveToItems 的 sig 缓存因此不重渲染该行；客户端字段（send_state /
  // delivery / interrupted / truncated）自然保留。内容变化的消息用 incoming
  // 的新对象（终结标记仍由下面的 carryTerminalFlags 搬运）。
  const prevById = new Map<string, LiveMessage>();
  for (const m of prev) {
    if (!isLocalId(m.id) && !prevById.has(m.id)) prevById.set(m.id, m);
  }
  const res: LiveMessage[] = list.map((m) => {
    const p = prevById.get(m.id);
    if (p && sameLiveContent(p, m)) return p;
    // incoming 里空正文的 assistant：若 prev 同 id 已有正文，避免被空文本覆盖
    if (m.role === "assistant" && !(m.text || "").trim() && p && (p.text || "").trim()) {
      return { ...m, text: p.text };
    }
    return m;
  });

  // 未确认的乐观用户消息留在末尾（超时标记 unconfirmed，不再永久假装已发）
  const unmatched = pendingUsers.filter((pu) => !matchedIdx.has(pu.id));
  for (const pu of unmatched) {
    // provisional 已证明送达：乐观气泡保留（DOM 用户消息还没进轮询窗口），但状态标 sent
    if (pu.client_msg_id && provCids.has(pu.client_msg_id)) res.push({ ...pu, send_state: "sent" });
    else res.push(pu);
  }

  // 乐观 assistant：只在它对应的用户消息已被确认、且网页在其后已有非空回复时才让位
  const lastPu = pendingUsers[pendingUsers.length - 1];
  let asstInIncoming = false;
  if (lastPu && matchedIdx.has(lastPu.id)) {
    const after = list.slice(matchedIdx.get(lastPu.id)! + 1);
    asstInIncoming = after.some(
      (m) => m.role === "assistant" && !!((m.text || "").trim() || m.buttons?.length || m.images?.length || m.files?.length)
    );
  }
  for (const pa of pendingAssts) {
    // provisional 已接管该轮次的回复展示，乐观占位让位
    if (pa.client_msg_id && provCids.has(pa.client_msg_id)) continue;
    if (asstInIncoming) continue;
    // 没有任何在途用户消息、且自身为空的占位直接丢弃，避免累积。
    // P1-1：生成中时不丢——用户刚被某次轮询确认、回复仍在流式生成时，
    // “无在途用户”也会成立，此时丢占位会让“正在输入”指示消失、并把
    // onInterrupted 推向 ai=-1。generating 未传（旧 daemon）时行为不变。
    if (!lastPu && !generating && !(pa.text || "").trim()) continue;
    // 用户消息已判定未送达，空占位不保留
    if (lastPu && !matchedIdx.has(lastPu.id) && lastPu.delivery && !(pa.text || "").trim()) continue;
    res.push(pa);
  }

  return expirePendingLive(carryTerminalFlags(prev, res), now);
}

/**
 * 增量合并（since_seq）：incoming 只有 seq > N 的新消息（+ 当前 provisional）。
 * 按 seq 去重/更新/排序；provisional 按 cid 替换旧 provisional 与乐观占位；
 * 新到的正式 assistant 消息意味着在途轮次已完成（单机最多一个在途轮次，§2.3.1），
 * 旧 provisional 与乐观 assistant 占位一并让位。
 */
function mergeDelta(prev: LiveMessage[], incoming: LiveMessage[], now: number): LiveMessage[] {
  const deduped = dedupeById(dedupeBySeq(incoming));
  const next: LiveMessage[] = [...prev];
  const bySeq = new Map<number, number>();
  next.forEach((m, i) => {
    if (m.seq !== undefined && m.seq !== null && !bySeq.has(m.seq)) bySeq.set(m.seq, i);
  });
  const dropped = new Set<number>();
  const dropWhere = (pred: (m: LiveMessage) => boolean) => {
    next.forEach((m, i) => {
      if (pred(m)) dropped.add(i);
    });
  };
  const appended: LiveMessage[] = [];
  for (const im of deduped) {
    if (im.provisional) {
      const cid = provisionalCid(im);
      if (cid) {
        dropWhere(
          (m) =>
            (m.provisional && provisionalCid(m) === cid) ||
            (m.role === "assistant" && m.id.startsWith("live-a-") && m.client_msg_id === cid),
        );
        // provisional 证明该轮次已送达：乐观用户气泡标 sent（DOM 用户消息可能还没进增量窗口）
        next.forEach((m, i) => {
          if (!dropped.has(i) && m.role === "user" && m.id.startsWith("live-u-") && m.client_msg_id === cid && m.send_state === "sending") {
            next[i] = { ...m, send_state: "sent" };
          }
        });
      }
      appended.push(im);
      continue;
    }
    if (im.seq !== undefined && im.seq !== null && bySeq.has(im.seq)) {
      const at = bySeq.get(im.seq)!;
      const p = next[at]!;
      // 同 seq 更新（正文增长）：空正文不覆盖已有正文
      next[at] = im.role === "assistant" && !(im.text || "").trim() && (p.text || "").trim() ? { ...im, text: p.text } : im;
      continue;
    }
    // 新消息：同 cid 的乐观用户气泡被确认（让位给正式消息）
    if (im.role === "user" && im.client_msg_id) {
      dropWhere((m) => m.role === "user" && m.id.startsWith("live-u-") && (m.client_msg_id || m.id) === im.client_msg_id);
    }
    // 新到的正式 assistant 回复：在途轮次已完成，旧 provisional 与乐观占位让位
    if (im.role === "assistant" && im.seq !== undefined && im.seq !== null) {
      dropWhere((m) => !!m.provisional || (m.role === "assistant" && m.id.startsWith("live-a-")));
    }
    appended.push(im);
  }
  const out = next.filter((_, i) => !dropped.has(i)).concat(appended);
  // 终结标记透传必须在排序前做：排序会把无 seq 的乐观用户消息排到回复之后，位置匹配失效
  const carried = carryTerminalFlags(prev, out);
  // 按 seq 排序（seq 缺失的乐观/临时候选稳定地留在末尾；Array.sort 是稳定的）
  carried.sort((a, b) => (a.seq ?? Number.POSITIVE_INFINITY) - (b.seq ?? Number.POSITIVE_INFINITY));
  return expirePendingLive(carried, now);
}
