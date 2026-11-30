// 与 controller dispatch 服务端的真实响应一致：machine / thread（会话）/ turn（轮次）/ message（事件）。
export type Kind = "output" | "user" | "progress" | "status" | "system" | "error" | "decision" | "decision_answer" | "decision_expired"
  | "decision_closed" | "child" | "child_done" | "relay" | "relay_progress" | "file" | "blocks" | "meta" | (string & {});
export type TurnStatus = "queued" | "running" | "done" | "failed" | "cancelled";
export type TurnKind = "task" | "turn" | "child" | "relay";

export interface TurnSummary {
  id: string; machine_id: string; title: string; status: TurnStatus; thread_id?: string | null; parent_id?: string | null;
  kind?: TurnKind; depth?: number; delegated_by?: string | null; awaiting?: boolean; agent_live?: boolean; phase?: string;
  rt_cursor?: number | null; prompt?: string; created_by?: string; created_at: string; claimed_at?: string | null; started_at?: string | null;
  finished_at?: string | null; result_summary?: string | null; error?: string | null; cancel_requested?: boolean;
  claimed_by?: string | null; lease_until?: string | null;
  handoff?: { at: string | null; eta_s: number | null; n: number; warned: boolean; taken_at: string | null; pending: boolean } | null;
  queue_ack?: string | null;
  /** 最近一次实时活动时间（服务端轮次对象原样返回，旧数据可能缺） */
  rt_live_at?: number | string | null;
  relay?: { target: string; session?: string | null; timeout_s: number; via: string } | null;
  need_agent?: boolean;
}
export interface DeltaData { turn_id: string; thread_id?: string; delta: string; done: boolean; }
export interface DEvent { id: number; turn_id: string; task_id?: string; seq: number; kind: Kind; text: string; created_at: string; turn?: TurnSummary | null; task?: TurnSummary | null }
export interface DecisionState {
  status: "open" | "answered" | "expired" | "closed"; option_id?: string | null; label?: string | null; text?: string | null;
  expires_at?: string | null; follow_up_turn_id?: string | null;
}
export interface ThreadTurn extends TurnSummary { events: DEvent[]; decisions: Record<string, DecisionState>; /** 增量响应里的老轮次只带新事件 */ _partial?: boolean }
export type ThreadTask = ThreadTurn;
export interface Thread {
  thread_id: string; turns: ThreadTurn[]; tasks?: ThreadTurn[]; cursor: number;
  /** 窗口读（尾窗/翻页/增量）标记与翻页状态；全量响应没有这些字段 */
  windowed?: boolean; delta?: boolean; has_more?: boolean; oldest_turn_id?: string | null;
  /** 合并时发现增量引用了窗口外的轮次，需要整窗重拉 */
  gap?: boolean;
}

export type Bucket = "active" | "awaiting" | "done" | "failed" | "closed" | (string & {});
/** 服务端推导的会话注意力状态：列表分区与状态 chip 的唯一事实源。 */
export type UiState = "idle" | "working" | "needs_you" | "error";
export interface ThreadRow {
  thread_id: string; machine_id: string; title: string; auto_title?: string; pinned: boolean; archived: boolean; deleted: boolean;
  deleted_at?: string | null; restorable?: boolean; bucket: Bucket; status: TurnStatus; ui_state: UiState; reason: string;
  latest_turn_id?: string; turns: number; children: number;
  children_active?: number; awaiting: number; cancel_requested?: boolean; created_at?: string; last_activity: string; last_ts: number;
  cursor: number; preview: { kind: Kind; text: string; turn_id?: string; at?: string } | null; relay?: boolean;
}

export interface Machine {
  id: string; display_name: string; tailscale_ip?: string | null; os?: string | null; registered: boolean; tailnet_online: boolean;
  /** 透传模式（无 turn 概念，消息直接收发）：由服务端按 live_gateway.VALID_ACCOUNTS 下发。 */
  passthrough?: boolean;
  heartbeat_live: boolean; mailbox_stalled?: boolean; last_heartbeat_at?: string | null; last_heartbeat_ago_s?: number | null; created_at?: string;
  operator_live?: boolean; wake?: { mode: string; max_s: number | null } | null;
  handoff_pending?: { turn_id: string; since: string; late: boolean } | null;
  /** 在线 presence：客户端每 3 秒刷新，服务端读它算 heartbeat_live。null = 从未上报或记录不可信。 */
  mailbox_presence_age_s?: number | null; mailbox_watcher_version?: string | null;
  current?: { queued?: number; running?: number; done?: number; failed?: number } | null; protocol?: number; capabilities?: string[];
  protocol_at?: string | null; runner?: string | null; upgraded?: boolean; alias?: string | null; pinned?: boolean; sort_order?: number | null;
  muted?: boolean; removed_at?: string | null;
  /** 这台 agent 自己浏览器里登录的 Hark 账号邮箱（v2 心跳上报 / Hark 中继回填 / 面板手填）；不是密钥。 */
  hark_account?: string | null; hark_account_src?: "agent" | "relay" | "user" | null; hark_account_at?: string | null;
  /** 本机 Hark 中继状态（SOP §C.0 v1.2.0，rt-1.5.0）：own 可中继本机 / main_confirm 用户主账号需确认 / main_allowed 主账号已允许 /
   *  unreported 未上报 / disabled 手动禁用。只用本机自己的 Hark，不跨机改派。老服务端只有 ok/reason。 */
  hark_relay_ok?: boolean | null; hark_relay_reason?: string | null;
  hark_relay_status?: "own" | "main_confirm" | "main_allowed" | "unreported" | "disabled" | null;
  /** 服务端实测的典型请求间隔（秒，p90）与据此给的离线宽限（秒）。 */
  hb_gap_s?: number | null; poll_grace_s?: number | null;
  /** 客户端构建号（随 presence 上报）与服务端当前构建的比对结果。 */
  client_version?: string | null; client_current?: string | null; client_state?: "synced" | "behind" | "unreported" | "unknown" | null;
}
export interface MachinesRes { machines: Machine[]; removed: Machine[]; generated_at?: string; server_protocol?: number; protocol_version?: string | null; fetchedAt?: number }

export interface FeedItem { id: number; turn_id: string; task_id?: string; seq: number; kind: Kind; text: string; created_at: string; machine_id: string; title: string; thread_id: string }
export interface Overview {
  machines: Machine[]; removed: Machine[]; stats: { machines_live: number; machines_registered: number; sessions_running: number; turns_queued: number;
    decisions_open: number; failed_24h: number; done_24h: number }; feed: FeedItem[]; cursor: number; rt?: Record<string, unknown>; generated_at?: string;
}
export interface SearchRes {
  q: string; turns: { id: string; thread_id: string; machine_id: string; title: string; status: TurnStatus; created_at: string }[];
  events: { id: number; turn_id: string; thread_id: string; kind: Kind; machine_id: string; title: string; created_at: string; snippet: string }[];
  files?: { id: string; turn_id: string; thread_id?: string; name: string; machine_id?: string }[];
}
export interface FileMeta {
  id: string; turn_id: string; name: string; size: number; mime: string; kind: "image" | "pdf" | "text" | "binary" | (string & {});
  meta?: { w?: number; h?: number; pages?: number }; source?: string; url?: string; status?: string; caption?: string | null;
}
export type ConnMode = "connecting" | "sse" | "poll" | "reconnecting" | "offline";

/** InstaBox 舰队（GET /api/v1/dispatch/instabox）：与 dispatch 任务舰队无关。 */
export type InstaboxBoxState = "running" | "paused" | "cooling" | "unknown";
export interface InstaboxAccount { id: string; ok: boolean; logged_in: boolean | null; busy: boolean | null }
export interface InstaboxBox {
  id: string; state: InstaboxBoxState; state_label: string;
  run_started_at: string | null; max_run_min: number | null;
  deadline: string | null; remaining_sec: number | null;
  elapsed_sec: number | null; progress: number | null;
  cooldown_until: string | null; cooldown_remaining_sec: number | null;
  last_decision: string | null; accounts: InstaboxAccount[];
}
export interface InstaboxFleet {
  success: boolean; updated_at: string;
  state_file: { path: string; age_sec: number | null; ok: boolean };
  warning: string | null; boxes: InstaboxBox[];
}
