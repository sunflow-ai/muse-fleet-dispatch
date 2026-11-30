"""web_client.dom: DOM 解析、脚本注入与消息清洗提取模块。

包含：
1. 页面正文至 Markdown 转换 (domToMarkdown)
2. 送达确认快照与判定算法 (_delivered_how)
3. 文本归一化与 Emoji/徽标剥离 (normalize_user_text, delivery_snippet)
4. 消息/附件/交互按钮提取脚本
5. 侧边栏与审批卡片 DOM 提取脚本
"""

import re
from typing import Optional, Dict, Any, List
from .models import SidebarStatus

UNDELIVERED_MARK = "未确认送达"

_EMOJI_RE = re.compile("[\U0001F000-\U0001FAFF\u2600-\u27BF\uFE0F\u200D]")


class SendNotDelivered(RuntimeError):
    """按下发送后，页面上始终没有出现这条用户消息（未送达）。调用方不得把它当作已发送。"""


def normalize_user_text(t: Optional[str]) -> str:
    """用户消息文本归一化：去掉「你：」前缀与「未确认送达」徽标，压缩空白"""
    t = re.sub(r"^(你|用户消息|我)[：:]\s*", "", (t or "").strip())
    t = t.rstrip()
    if t.endswith(UNDELIVERED_MARK):
        t = t[: -len(UNDELIVERED_MARK)]
    t = _EMOJI_RE.sub("", t)
    t = " ".join(t.split())
    # 长文本页面可能折叠/改写换行：只比前 120 字
    return t[:120]


def delivery_snippet(text: str) -> str:
    """送达校验用的文本片段：压缩空白，取最长的无 emoji 片段前 24 字（页面 innerText 与输入原文可能在 emoji/换行上不一致）"""
    collapsed = " ".join((text or "").split())
    parts = [s.strip() for s in _EMOJI_RE.split(collapsed) if s.strip()]
    return (max(parts, key=len) if parts else "")[:24]


def delivered_match(before: Dict[str, Any], after: Dict[str, Any], snip: str):
    """对比发送前后快照判定是否送达，并返回匹配到的新用户气泡 id。

    返回 (how, dom_msg_id)：how 同 delivered_how；dom_msg_id 仅在 how == "item"
    且页面给了气泡 id 时非空——"text" 形态（消息在排队条等非气泡处）没有气泡，
    返回 None。v2 §2.2.1：sent 回执需要这个 id（收据必须按 id 绑定，不能只按文本）。
    """
    b_users = before.get("users") or []
    a_users = after.get("users") or []
    b_ids = {u.get("id") for u in b_users if u.get("id")}
    new_users = [u for u in a_users if u.get("id") and u.get("id") not in b_ids]
    if not new_users and len(a_users) > len(b_users):
        new_users = a_users[len(b_users):]
    matched = [u for u in new_users if snip and snip in (u.get("text") or "")]
    if matched:
        return "item", matched[-1].get("id") or None
    if len(snip) >= 4 and int(after.get("occ") or 0) > int(before.get("occ") or 0):
        return "text", None
    return None, None


def delivered_how(before: Dict[str, Any], after: Dict[str, Any], snip: str) -> Optional[str]:
    """对比发送前后快照判定是否送达：
    - "item"：出现了新的用户气泡且包含片段（以 id 为准；页面无 id 时以数量增加为准）
    - "text"：片段在页面正文出现次数增加（覆盖页面把消息放进排队条等非气泡形态）；片段太短不采信
    """
    how, _ = delivered_match(before, after, snip)
    return how


# 审批类按钮文案（全字匹配；v2 §2.2.4 / C13 的 daemon 侧唯一定义）。
# 由 client.py 流式检测的 POS_RE/NEG_RE 与 get_messages JS 的子串版取并集而来：
# 审批按钮点击后不产生用户气泡，点击验证返回 verified=null，调用方不得对其做
# 发送兜底（否则会把"同意"当聊天消息发出去）。get_messages JS 里的子串版用于
# 页面扫描（找卡片），判定语义不同，不合并。
APPROVAL_POS_RE = re.compile(
    r"^(允许|总是允许|本次允许|同意|授权|批准|信任|allow|always allow|allow once|approve|grant|authorize|accept|permit)$",
    re.I,
)
APPROVAL_NEG_RE = re.compile(
    r"^(拒绝|禁止|阻止|不允许|不批准|取消|deny|reject|decline|block|disallow|never allow|don'?t allow|cancel)$",
    re.I,
)


def is_approval_button_text(text: Optional[str]) -> bool:
    """按钮文案是否属于审批类（允许/拒绝二选一）。"""
    s = (text or "").strip()
    if not s:
        return False
    return bool(APPROVAL_POS_RE.match(s) or APPROVAL_NEG_RE.match(s))


# 只认真正的「停止生成」按钮：与 stop_generation / 推流检测同一套规则（排除任务卡片「停止任务」与弹窗内按钮），且要求可见
JS_STOP_GEN_VISIBLE = r"""() => {
    const cands = Array.from(document.querySelectorAll("button[aria-label*='Stop' i], button[aria-label*='停止' i], button.stop-generating-button, button[data-testid*='stop' i], form button, div[class*='input'] button"));
    return cands.some(b => {
        if (!b || b.disabled) return false;
        const r = b.getBoundingClientRect();
        if (!(r.width > 0 && r.height > 0)) return false;
        const aria = (b.getAttribute("aria-label") || "").trim().toLowerCase();
        const txt = (b.innerText || "").trim().toLowerCase();
        if (aria.includes("任务") || aria.includes("task") || txt.includes("任务") || txt.includes("task")) return false;
        if (b.closest("[role='dialog'], [role='alertdialog'], [class*='modal']")) return false;
        if (aria.includes("stop generating") || aria.includes("停止生成")) return true;
        if (/^(stop|停止|停止生成)$/i.test(txt)) return true;
        if (b.classList.contains("stop-generating-button") || (b.getAttribute("data-testid") || "").toLowerCase().includes("stop")) return true;
        const inInput = !!b.closest("form, [class*='input'], [class*='composer']");
        return inInput && (aria.includes("stop") || aria.includes("停止") || txt.includes("stop") || txt.includes("停止"));
    });
}"""

# 送达快照：用户气泡（id + 文本）与片段在页面正文中的出现次数（不含输入框自身内容）
JS_DELIVERY_SNAPSHOT = r"""(snip) => {
    const norm = s => (s || "").replace(/\s+/g, " ").trim();
    const users = Array.from(document.querySelectorAll("div[data-message-item='true'][data-message-role='user']"))
        .map(el => ({ id: el.getAttribute("data-message-id") || "", text: norm(el.innerText) }));
    const count = (hay) => { if (!snip) return 0; let n = 0, i = 0; while ((i = hay.indexOf(snip, i)) !== -1) { n++; i += snip.length; } return n; };
    let occ = count(norm(document.body ? document.body.innerText : ""));
    // contenteditable 输入框的内容会计入 body.innerText，扣掉
    for (const el of document.querySelectorAll("[contenteditable='true']")) occ -= count(norm(el.innerText));
    return { users, occ: Math.max(0, occ) };
}"""

JS_DOM_TO_MARKDOWN = r"""
const domToMarkdown = (node) => {
    if (!node) return "";
    if (node.nodeType === Node.TEXT_NODE) return node.textContent;
    if (node.nodeType !== Node.ELEMENT_NODE) return "";

    const tag = node.tagName.toLowerCase();
    if (tag === "button" || tag === "svg" || tag === "path" || tag === "style" || tag === "script") return "";
    const aria = (node.getAttribute("aria-label") || "").toLowerCase();
    if (aria.includes("选项") || aria.includes("复制") || aria.includes("回复") || aria.includes("心情")) return "";

    // 严格过滤系统状态胶囊、排队指示器、任务小部件、中间态指示器与快照控件等非正文碎屑
    const clsLower = (typeof node.className === "string" ? node.className : "").toLowerCase();
    if (clsLower.includes("badge") || clsLower.includes("status-pill") || clsLower.includes("queue") || 
        clsLower.includes("task-item") || clsLower.includes("interim") || clsLower.includes("indicator") || 
        clsLower.includes("chip") || clsLower.includes("toast")) {
        return "";
    }
    const roleAttr = (node.getAttribute("role") || "").toLowerCase();
    if (roleAttr === "status" || roleAttr === "progressbar" || roleAttr === "alert") return "";
    if (node.hasAttribute("aria-live")) return "";
    const styleAttr = node.getAttribute("style") || "";
    if (styleAttr.includes("browser-snapshot")) return "";

    const sdown = node.getAttribute("data-streamdown") || "";
    const cls = typeof node.className === "string" ? node.className : "";

    const isBold = sdown === "strong" || tag === "strong" || tag === "b" || cls.includes("font-semibold") || cls.includes("font-bold");
    const isItalic = sdown === "em" || tag === "em" || tag === "i";
    const isDel = sdown === "del" || tag === "del" || tag === "s";
    const isPre = tag === "pre" || sdown === "code-block";
    const isCodeInline = tag === "code" && node.parentElement?.tagName.toLowerCase() !== "pre";
    const isHeading = tag.startsWith("h") && tag.length === 2;
    const isLink = tag === "a";
    const isLi = tag === "li" || sdown === "list-item";
    const isUl = tag === "ul" || sdown === "unordered-list";
    const isOl = tag === "ol" || sdown === "ordered-list";
    const isTable = tag === "table";
    const isQuote = tag === "blockquote";

    if (isPre) {
        const codeEl = node.querySelector("code") || node;
        const codeText = (codeEl.textContent || "").trim();
        const lang = (codeEl.className || "").match(/language-(\w+)/)?.[1] || "";
        return "\n\n```" + lang + "\n" + codeText + "\n```\n\n";
    }

    if (isTable) {
        const rows = Array.from(node.querySelectorAll("tr"));
        if (rows.length === 0) return "";
        const mdRows = [];
        rows.forEach((tr, rIdx) => {
            const cells = Array.from(tr.querySelectorAll("th, td")).map(c => domToMarkdown(c).trim());
            mdRows.push("| " + cells.join(" | ") + " |");
            if (rIdx === 0) {
                mdRows.push("| " + cells.map(() => "---").join(" | ") + " |");
            }
        });
        return "\n\n" + mdRows.join("\n") + "\n\n";
    }

    const childrenMd = Array.from(node.childNodes).map(domToMarkdown).join("");
    const trimmed = childrenMd.trim();
    if (!trimmed && tag !== "hr") return childrenMd;

    if (isBold) return "**" + trimmed + "**";
    if (isItalic) return "*" + trimmed + "*";
    if (isDel) return "~~" + trimmed + "~~";
    if (isCodeInline) return "`" + trimmed + "`";
    if (isHeading) {
        const level = parseInt(tag[1]) || 3;
        return "\n\n" + "#".repeat(level) + " " + trimmed + "\n\n";
    }
    if (isLink) {
        const href = node.getAttribute("href") || "";
        if (href && !href.startsWith("javascript:")) {
            return "[" + (trimmed || "链接") + "](" + href + ")";
        }
        return trimmed;
    }
    if (isQuote) return "\n\n> " + trimmed.replace(/\n/g, "\n> ") + "\n\n";
    if (isLi) return "\n- " + trimmed;
    if (isUl || isOl) return "\n" + childrenMd + "\n";
    if (tag === "p") return "\n\n" + trimmed + "\n\n";
    if (tag === "hr") return "\n\n---\n\n";
    if (tag === "br") return "\n";

    return childrenMd;
};
"""

JS_EXTRACT_SIDEBAR = r"""() => {
    const avatar = Array.from(document.querySelectorAll("div")).find(e => e.className && e.className.includes("status-avatar"));
    const panel = avatar ? (avatar.closest(".border-fill-divider") || avatar.closest(".absolute")) : null;
    if (!panel) return null;
    const text = (panel.innerText || "").trim();
    const lines = text.split("\n").map(l => l.trim()).filter(l => l.length > 0);
    return {
        raw_text: text,
        lines: lines
    };
}"""


def parse_sidebar_data(data: Optional[Dict[str, Any]]) -> Optional[SidebarStatus]:
    """将 DOM 提取的原始数据结构化解析为 SidebarStatus"""
    if not data:
        return None

    lines = data.get("lines", [])
    raw = data.get("raw_text", "")
    machine_name = lines[0] if lines else "unknown"
    connected = "已连接" in raw or "Connected" in raw

    scheduled_tasks: List[str] = []
    activities: List[Dict[str, str]] = []
    in_scheduled = False
    in_activities = False

    for line in lines:
        line_lower = line.lower()
        if "预定任务" in line or "scheduled tasks" in line_lower:
            in_scheduled = True
            in_activities = False
            continue
        if line in ["今天", "昨天", "前天"] or line_lower in ["today", "yesterday"]:
            in_scheduled = False
            in_activities = True
            continue
        if line.startswith("查看所有") or line_lower.startswith("see all"):
            in_scheduled = False
            continue

        if in_scheduled:
            scheduled_tasks.append(line)
        elif in_activities:
            activities.append({"item": line})

    return SidebarStatus(
        machine_name=machine_name,
        connected=connected,
        scheduled_tasks=scheduled_tasks,
        recent_activities=activities[:10],
        raw_text=raw,
    )

# ---------------------------------------------------------------------------
# Hark 页面适配（2026-11-16）
# 背景：本客户端的消息读取/送达校验/推流都基于 muse.ai 页面原生的
# div[data-message-item='true'] + data-message-role + data-message-id 约定；
# Hark 页面没有这套属性（其消息元素是 [data-message-id][data-entry-kind='message']，
# 且原生就带 data-message-id），导致守护进程读不到任何 Hark 消息、送达校验恒失败。
# JS_HARK_TAGGER 只在 hark.com 运行：把 Hark 消息元素补上 data-message-item 与
# data-message-role（角色按气泡 flex 容器的 computed align-self 判定：
# flex-end=用户，flex-start=助手），并给正文容器补 data-message-part='text'
# 让既有提取逻辑能拿到干净正文（避开悬停时间戳）。MutationObserver 只盯 document.body
# （HEAD 排除在外：页面每秒往 HEAD 注 modulepreload link，全文档监听会把每次变动都变成
# 全量扫描，2026-11-16 实测 GPU 进程因此跑满约 300%）；回调只收触及消息的变动，每条消息
# 的 role 只算一次（done WeakSet），防抖 1000ms，写属性期间断开 observer；句柄挂在
# window.__harkTagger（observer/flush/scan/stop/start），供 kill-switch 验证用。
# SPA 重渲染/新消息到达都会自动跟上；角色判定不依赖任何哈希类名。
JS_HARK_TAGGER = r"""(() => {
  try {
    if (!/(^|\.)hark\.com$/.test(location.hostname)) return;
    if (window.__harkTaggerInstalled) { if (window.__harkTagScan) window.__harkTagScan(); return; }
    window.__harkTaggerInstalled = true;

    // 性能优化：关闭 Hark 全屏天空/WebGL 画布、高斯模糊与 60FPS 无限 SVG 循环，释放 CPU 算力
    try {
      if (!document.getElementById("__hark_perf_style")) {
        const style = document.createElement("style");
        style.id = "__hark_perf_style";
        style.textContent = `
          #sky-root, canvas#gl, canvas#skyfreeze { display: none !important; }
          *, *::before, *::after {
            animation-duration: 0.001s !important;
            animation-iteration-count: 1 !important;
            backdrop-filter: none !important;
            -webkit-backdrop-filter: none !important;
          }
        `;
        (document.head || document.body).appendChild(style);
      }
    } catch (e) {}

    const SEL = "[data-message-id][data-entry-kind='message']";
    const TRIG = "[data-message-timestamp-trigger='true']";
    const DEBOUNCE_MS = 1000;
    const OPTS = { childList: true, subtree: true };
    const done = new WeakSet();   // role finalized from a recognized align-self value; never recompute
    const USER_AS = new Set(["flex-end", "end", "self-end", "flow-end"]);
    const ASSIST_AS = new Set(["flex-start", "start", "self-start", "flow-start"]);
    const retries = new WeakMap();   // el -> attempts while align-self is unresolved (e.g. auto)
    const MAX_RETRY = 5;
    const pending = new Set();
    let timer = null;

    const isTagged = (el) =>
      el.getAttribute("data-message-item") === "true" && el.hasAttribute("data-message-role");

    // align-self of the trigger's flex parent; flow-end/flex-end = user, flow-start/flex-start = assistant.
    // Unrecognized values (auto = styles not ready yet) do not finalize; retried up to MAX_RETRY times.
    const roleOf = (el) => {
      const trig = el.querySelector(TRIG);
      const flex = trig ? trig.parentElement : null;
      let role = "assistant";
      let final = false;
      if (flex) {
        const as = (window.getComputedStyle(flex).alignSelf || "").trim();
        if (USER_AS.has(as)) { role = "user"; final = true; }
        else if (ASSIST_AS.has(as)) { final = true; }
        // anything else (auto, empty): styles not ready, do not finalize
      }
      return { trig: trig, role: role, final: final, hasFlex: !!flex };
    };

    // Skip messages already finalized, unless the page stripped our attributes.
    const enqueue = (el) => {
      try {
        if (!el || el.tagName !== "DIV") return;
        if (done.has(el) && isTagged(el)) return;
        pending.add(el);
      } catch (e) {}
    };

    const startObs = () => { try { if (document.body) obs.observe(document.body, OPTS); } catch (e) {} };

    const flush = () => {
      if (timer) { clearTimeout(timer); timer = null; }
      if (!pending.size) return;
      try {
        const items = Array.from(pending);
        pending.clear();
        // Read phase: all computed-style reads first, no writes in between.
        const results = [];
        for (const el of items) {
          try { if (el.isConnected) results.push([el, roleOf(el)]); } catch (e) {}
        }
        // Write phase with the observer off, so our writes never feed back.
        const retryLater = [];
        try { obs.disconnect(); } catch (e) {}
        for (const [el, r] of results) {
          try {
            if (el.getAttribute("data-message-role") !== r.role) el.setAttribute("data-message-role", r.role);
            if (el.getAttribute("data-message-item") !== "true") el.setAttribute("data-message-item", "true");
            if (r.trig && r.trig.getAttribute("data-message-part") !== "text") r.trig.setAttribute("data-message-part", "text");
            if (r.final) { done.add(el); retries.delete(el); }
            else if (r.hasFlex) {
              const n = (retries.get(el) || 0) + 1;
              if (n <= MAX_RETRY) { retries.set(el, n); retryLater.push(el); }
            }
          } catch (e) {}
        }
        try { retryLater.forEach(enqueue); } catch (e) {}
      } catch (e) {}
      startObs();
      schedule();   // picks up retryLater, one debounce (1000ms) later
    };

    const schedule = () => { if (pending.size && !timer) timer = setTimeout(flush, DEBOUNCE_MS); };

    // Only mutations that touch a message reach the queue; everything else is dropped.
    const obs = new MutationObserver((list) => {
      try {
        for (const m of list) {
          const t = m.target;
          if (t && t.nodeType === 1) {
            const host = t.closest(SEL);          // change inside an existing message
            if (host) enqueue(host);
          }
          for (const n of m.addedNodes) {
            if (n.nodeType !== 1) continue;
            if (n.matches(SEL)) enqueue(n);       // a new message node
            else if (n.firstElementChild) n.querySelectorAll(SEL).forEach(enqueue);  // a batch of messages
          }
        }
        schedule();
      } catch (e) {}
    });

    // Kept for compatibility: immediate pass, but only untagged / unfinalized messages.
    const scan = () => { try { document.querySelectorAll(SEL).forEach(enqueue); flush(); } catch (e) {} };

    window.__harkTagScan = scan;
    window.__harkTagger = {
      observer: obs,
      flush: flush,
      scan: scan,
      stop: () => { try { obs.disconnect(); if (timer) clearTimeout(timer); timer = null; pending.clear(); } catch (e) {} },
      start: startObs
    };

    const boot = () => { startObs(); scan(); };
    if (document.body) boot();
    else document.addEventListener("DOMContentLoaded", boot, { once: true });
  } catch (e) {}
})()"""

# Hark「正在重新连接」横幅可见性检测：页面长连接卡死时该横幅会常驻，
# 正常闪断只会短暂出现。返回 true 表示当前可见。
JS_HARK_RECONNECTING = r"""() => {
  const needles = ["正在重新连接", "Reconnecting"];
  const els = Array.from(document.querySelectorAll("span, div"));
  return els.some(el => {
    const t = (el.textContent || "").trim();
    if (t.length > 30 || !needles.some(x => t.startsWith(x))) return false;
    const r = el.getBoundingClientRect();
    if (r.width <= 0 || r.height <= 0) return false;
    const cs = window.getComputedStyle(el);
    return cs.display !== "none" && cs.visibility !== "hidden";
  });
}"""

