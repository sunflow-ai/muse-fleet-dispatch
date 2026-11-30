// 盒子直连配置（2026-11-17）：浏览器直调盒子 daemon 公开接口（/api/messages、
// /api/chat）用的令牌与 base URL。配置来自 workbench 后端 /api/dispatch/direct-config
// （同源 + 登录双重门禁），只存内存、不进 localStorage、不打日志（令牌值绝不出现
// 在任何输出里）。取不到配置（未登录、端点未部署、网络失败）时返回 null，调用方
// 走原有后端网关路径；bases 里没有的账号（controller 本机 agent-alpha/agent-beta）同样走后端。
//
// 熔断保护（v2 毫秒体验）：直连失败（超时或网络错误）达到 2 次后自动熔断 60 秒，
// 期间 directFor 返回 null 毫秒级回退至后端 SSH 隧道网关，彻底杜绝无谓的公网超时等待。
import { detectApiRoot } from "./api";

export interface DirectConfig {
  token: string;
  bases: Record<string, string>;
  accounts?: string[];
}

export interface DirectTarget {
  base: string;
  token: string;
}

export const CIRCUIT_MAX_FAILURES = 2;
export const CIRCUIT_COOLDOWN_MS = 60_000;

interface CircuitState {
  failures: number;
  brokenUntil: number;
}

const circuitStates = new Map<string, CircuitState>();

export function reportDirectFailure(account: string, now = Date.now()): void {
  const st = circuitStates.get(account) ?? { failures: 0, brokenUntil: 0 };
  st.failures += 1;
  if (st.failures >= CIRCUIT_MAX_FAILURES) {
    st.brokenUntil = now + CIRCUIT_COOLDOWN_MS;
  }
  circuitStates.set(account, st);
}

export function reportDirectSuccess(account: string): void {
  circuitStates.delete(account);
}

export function isDirectCircuitBroken(account: string, now = Date.now()): boolean {
  const st = circuitStates.get(account);
  if (!st) return false;
  if (st.brokenUntil > 0 && now < st.brokenUntil) {
    return true;
  }
  if (st.brokenUntil > 0 && now >= st.brokenUntil) {
    // 冷却时间到，允许单次探测（半开）；先清除 brokenUntil，若再失败会立即再次熔断
    st.brokenUntil = 0;
    st.failures = CIRCUIT_MAX_FAILURES - 1;
    circuitStates.set(account, st);
    return false;
  }
  return false;
}

export function resetDirectCircuit(): void {
  circuitStates.clear();
}

/** 页面生命周期内只拉一次；失败也缓存 null，避免每轮轮询都多一次请求。 */
let cached: Promise<DirectConfig | null> | null = null;

async function loadConfig(fetchFn: typeof fetch): Promise<DirectConfig | null> {
  try {
    const r = await fetchFn(`${detectApiRoot()}/dispatch/direct-config`, {
      credentials: "same-origin",
      headers: { Accept: "application/json" },
    });
    if (!r.ok) return null;
    const d = (await r.json()) as Partial<DirectConfig>;
    if (typeof d.token !== "string" || !d.token) return null;
    if (typeof d.bases !== "object" || d.bases === null) return null;
    return { token: d.token, bases: d.bases as Record<string, string>, accounts: d.accounts };
  } catch {
    return null;
  }
}

export function getDirectConfig(fetchFn: typeof fetch = fetch): Promise<DirectConfig | null> {
  if (!cached) cached = loadConfig(fetchFn);
  return cached;
}

/** 该账号是否有直连目标：bases 里有且未熔断即直连，否则走后端网关。 */
export async function directFor(account: string, fetchFn?: typeof fetch, now = Date.now()): Promise<DirectTarget | null> {
  if (isDirectCircuitBroken(account, now)) {
    return null;
  }
  const cfg = await getDirectConfig(fetchFn);
  if (!cfg) return null;
  const base = cfg.bases[account];
  if (typeof base !== "string" || !base) return null;
  return { base, token: cfg.token };
}

export interface DirectViewportResult {
  status: number;
  blob?: Blob;
  etag?: string | null;
}

/**
 * 直连拉取视口截图（2026-11-18）：
 * 盒子账号直接从美西节点拉取 scale=0.5&quality=35&fmt=webp 轻量快照，砍掉 controller 中间折返；
 * 支持 ETag / 304 条件请求，未变动时不下载图片。
 * 成功返回 { status, blob?, etag? }；非直连账号、熔断中或网络异常时返回 null，调用方回退网关。
 */
export async function fetchDirectViewport(
  account: string,
  etag?: string,
  fetchFn: typeof fetch = fetch
): Promise<DirectViewportResult | null> {
  const direct = await directFor(account, fetchFn);
  if (!direct) return null;

  const url = `${direct.base}/api/screenshot?machine_id=${encodeURIComponent(account)}&scale=0.5&quality=35&fmt=webp`;
  const headers: Record<string, string> = {
    Authorization: `Bearer ${direct.token}`,
  };
  if (etag) headers["If-None-Match"] = etag;

  const ctrl = new AbortController();
  const timer = setTimeout(() => ctrl.abort(), 6000);
  try {
    const res = await fetchFn(url, {
      cache: "no-store",
      headers,
      signal: ctrl.signal,
    });
    clearTimeout(timer);

    if (res.status === 304) {
      reportDirectSuccess(account);
      return { status: 304, etag };
    }
    if (!res.ok) {
      reportDirectFailure(account);
      return null;
    }
    const blob = await res.blob();
    const newEtag = res.headers.get("ETag");
    reportDirectSuccess(account);
    return { status: res.status, blob, etag: newEtag };
  } catch {
    clearTimeout(timer);
    reportDirectFailure(account);
    return null;
  }
}

/** 测试用：清掉缓存的配置与熔断器（下次重新拉取）。 */
export function resetDirectConfig(): void {
  cached = null;
  resetDirectCircuit();
}

/** 测试用：注入配置（跳过网络拉取）。 */
export function setDirectConfigForTest(cfg: DirectConfig | null): void {
  cached = Promise.resolve(cfg);
}
