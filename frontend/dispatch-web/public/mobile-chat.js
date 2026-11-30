/*
 * 调度面板 · 移动端聊天增强层（mx）
 * ------------------------------------------------------------------
 * 只作用于前端 DOM，不改 React 源码、不调后端 API、不改任何数据。
 * 面板 React 源码不在 controller 上，所以以独立文件挂在 index.html 后面；
 * 所有选择器都做了存在性判断，React 结构变了只会"不生效"，不会报错或挡住原功能。
 *
 * 关闭：URL 加 ?mx=0（记住），?mx=1 恢复；或 localStorage.setItem("dsp-mx","off")。
 *
 * 功能：
 *  1. 长按消息 → 底部操作面板（复制 / 引用回复 / 选择文字 / 编辑后重发[仅自己的消息]），带触感反馈
 *  2. 消息向右滑动 → 引用回复（Telegram 手势）
 *  3. 引用条：输入框上方显示被引用内容，点它跳回原消息并高亮，× 取消（同时移除输入框里的引用前缀）
 *  4. 代码块右上角"复制"按钮 + 复制成功反馈（按钮变 ✓ 已复制 + 顶部 toast）
 *  5. 输入框聚焦 / 键盘弹出时，消息列表自动贴底；iOS Safari 键盘弹出时按 visualViewport 收缩布局，不顶乱
 *  6. 触摸目标 ≥ 44px、点击高亮去除、列表 overscroll 隔离、安全区、横屏收窄、减少动态效果偏好
 */
(function () {
  "use strict";
  var KEY = "dsp-mx";
  try {
    var q = location.search;
    if (/[?&]mx=0\b/.test(q)) localStorage.setItem(KEY, "off");
    else if (/[?&]mx=1\b/.test(q)) localStorage.removeItem(KEY);
    if (localStorage.getItem(KEY) === "off") return;
  } catch (e) {}
  if (window.__DSP_CLASSIC) return; // 旧版 ui3 不处理

  var doc = document, root = doc.documentElement;
  var coarse = matchMedia("(pointer: coarse)").matches;
  root.classList.add("mx");
  if (coarse) root.classList.add("mx-touch");

  // ---------- 选择器（集中在这里，React 结构变了只需改这几行） ----------
  var SEL_BUBBLE = ".msg-in .rounded-2xl.select-text";        // 你 / agent / Hark 的消息气泡
  var SEL_TEXTAREA = 'textarea[enterkeyhint="send"]';        // 底部输入框
  var SEL_LIST = ".scroll-thin.overflow-y-auto";             // 消息滚动区

  function $(s, el) { return (el || doc).querySelector(s); }
  function closest(el, s) { return el && el.closest ? el.closest(s) : null; }
  function vibrate(ms) { try { navigator.vibrate && navigator.vibrate(ms || 10); } catch (e) {} }
  function textOf(b) {
    var c = b.cloneNode(true), x = c.querySelectorAll(".mx-code-bar,.mx-q,button,[aria-hidden=true]");
    for (var i = 0; i < x.length; i++) x[i].remove();
    // innerText 需要元素在文档里才能保留换行；克隆体临时挂到屏外
    c.style.cssText = "position:fixed;left:-9999px;top:0;width:" + (b.clientWidth || 300) + "px"; doc.body.appendChild(c);
    var t = c.innerText || c.textContent || ""; c.remove();
    return t.replace(/\u200b/g, "").replace(/\n{3,}/g, "\n\n").trim(); }
  function isMine(b) { return !!closest(b, '[data-sender="me"]'); }
  function senderOf(b) {
    if (isMine(b)) return "你";
    var row = closest(b, ".msg-in"), n = row && row.querySelector(".text-muted .font-medium, .font-semibold");
    var t = n && n.textContent.trim();
    return t && t.length < 40 ? t : "对方";
  }
  function timeOf(b) {
    // 找本条或同组最近的 <time title="完整时间">
    var row = closest(b, ".msg-in");
    for (var el = row, i = 0; el && i < 30; el = el.previousElementSibling, i++) {
      var t = el.querySelector && el.querySelector("time[title]");
      if (t) return t.getAttribute("title");
    }
    return "";
  }
  function listOf(el) { var l = closest(el, SEL_LIST); return l || $(SEL_LIST + ".h-full"); }
  function nearBottom(l, px) { return l.scrollHeight - l.scrollTop - l.clientHeight < (px || 160); }
  function toBottom(l, smooth) { if (l) l.scrollTo({ top: l.scrollHeight, behavior: smooth ? "smooth" : "auto" }); }

  // ---------- toast ----------
  var toastEl, toastT;
  function toast(msg, ok) {
    if (!toastEl) {
      toastEl = doc.createElement("div");
      toastEl.className = "mx-toast"; toastEl.setAttribute("role", "status"); toastEl.setAttribute("aria-live", "polite");
      doc.body.appendChild(toastEl);
    }
    toastEl.textContent = (ok === false ? "⚠ " : "✓ ") + msg;
    toastEl.classList.add("on");
    clearTimeout(toastT); toastT = setTimeout(function () { toastEl.classList.remove("on"); }, 1600);
  }

  // ---------- 复制 ----------
  function legacyCopy(text) {
    var t = doc.createElement("textarea");
    t.value = text; t.setAttribute("readonly", "");
    t.style.cssText = "position:fixed;top:0;left:0;width:1px;height:1px;opacity:0;font-size:16px";
    doc.body.appendChild(t); t.focus({ preventScroll: true }); t.select(); t.setSelectionRange(0, text.length);
    var ok = false; try { ok = doc.execCommand("copy"); } catch (e) {}
    t.remove(); return ok;
  }
  function copy(text, what) {
    var done = function (ok) { vibrate(ok ? 10 : 30); toast(ok ? (what || "内容") + "已复制" : "复制失败，请长按文字手动选择", ok); return ok; };
    if (window.isSecureContext && navigator.clipboard && navigator.clipboard.writeText) {
      return navigator.clipboard.writeText(text).then(function () { return done(true); }, function () { return done(legacyCopy(text)); });
    }
    // 面板走 http://198.51.100.controller（非安全上下文），clipboard API 不可用，走 execCommand
    return Promise.resolve(done(legacyCopy(text)));
  }

  // ---------- 给 React 受控 textarea 写值 ----------
  var setVal = Object.getOwnPropertyDescriptor(HTMLTextAreaElement.prototype, "value").set;
  function writeTA(ta, v) { setVal.call(ta, v); ta.dispatchEvent(new Event("input", { bubbles: true })); }

  // ---------- 引用回复 ----------
  var reply = null; // {bubble, prefix}
  var barEl;
  function quoteLine(s) { s = s.replace(/\s+/g, " ").trim(); return s.length > 80 ? s.slice(0, 80) + "…" : s; }
  function startReply(b) {
    var ta = $(SEL_TEXTAREA); if (!ta || ta.disabled) { toast("当前不能回复", false); return; }
    cancelReply(true);
    var who = senderOf(b), q = quoteLine(textOf(b));
    var prefix = "> 回复 " + who + "：" + q + "\n\n";
    writeTA(ta, prefix + ta.value);
    reply = { bubble: b, prefix: prefix };
    if (!barEl) {
      barEl = doc.createElement("div"); barEl.className = "mx-reply";
      barEl.innerHTML = '<button type="button" class="mx-reply-go" aria-label="跳到被引用的消息"><span class="mx-reply-who"></span><span class="mx-reply-txt"></span></button><button type="button" class="mx-reply-x" aria-label="取消引用">×</button>';
      barEl.querySelector(".mx-reply-go").addEventListener("click", function () { if (reply) jumpTo(reply.bubble); });
      barEl.querySelector(".mx-reply-x").addEventListener("click", function () { cancelReply(false); var t = $(SEL_TEXTAREA); t && t.focus(); });
    }
    barEl.querySelector(".mx-reply-who").textContent = "回复 " + who;
    barEl.querySelector(".mx-reply-txt").textContent = q || "（无文字内容）";
    placeBar();
    vibrate(8);
    var l = listOf(b);
    ta.focus({ preventScroll: true });
    ta.setSelectionRange(ta.value.length, ta.value.length);
    setTimeout(function () { toBottom(l); }, 50);
  }
  function placeBar() {
    var ta = $(SEL_TEXTAREA); if (!ta || !barEl || !reply) return;
    var box = closest(ta, ".rounded-2xl") || ta.parentElement; // 输入框外框
    if (box && box.parentElement && barEl.nextElementSibling !== box) box.parentElement.insertBefore(barEl, box);
  }
  function cancelReply(silent) {
    if (!reply) return;
    var ta = $(SEL_TEXTAREA);
    if (ta && ta.value.indexOf(reply.prefix) === 0) writeTA(ta, ta.value.slice(reply.prefix.length));
    reply = null; if (barEl) barEl.remove();
  }
  function jumpTo(b) {
    if (!b || !b.isConnected) { toast("原消息已不在当前列表", false); return; }
    b.scrollIntoView({ behavior: "smooth", block: "center" });
    b.classList.remove("mx-flash"); void b.offsetWidth; b.classList.add("mx-flash");
    setTimeout(function () { b.classList.remove("mx-flash"); }, 1400);
  }

  // ---------- 操作面板（长按） ----------
  var sheet, sheetBubble;
  var openedAt = 0;
  function openSheet(b) {
    sheetBubble = b; openedAt = Date.now();
    if (!sheet) {
      sheet = doc.createElement("div"); sheet.className = "mx-sheet"; sheet.setAttribute("role", "dialog"); sheet.setAttribute("aria-modal", "true"); sheet.setAttribute("aria-label", "消息操作");
      sheet.innerHTML = '<div class="mx-sheet-bg" data-a="close"></div><div class="mx-sheet-card"><div class="mx-sheet-head"><span class="mx-sheet-who"></span><span class="mx-sheet-time"></span></div><div class="mx-sheet-prev"></div><div class="mx-sheet-acts"></div><button type="button" class="mx-sheet-cancel" data-a="close">取消</button></div>';
      sheet.addEventListener("click", function (e) {
        var a = e.target.closest("[data-a]"); if (!a) return;
        if (Date.now() - openedAt < 450) return; // 长按松手时浏览器补发的 click，不算点击
        var act = a.getAttribute("data-a"), bb = sheetBubble; closeSheet();
        if (!bb) return;
        if (act === "copy") copy(textOf(bb), "消息");
        else if (act === "reply") startReply(bb);
        else if (act === "select") selectText(bb);
        else if (act === "edit") editResend(bb);
      });
      doc.addEventListener("keydown", function (e) { if (e.key === "Escape" && sheet.classList.contains("on")) closeSheet(); });
      doc.body.appendChild(sheet);
    }
    var acts = [["copy", "复制"], ["reply", "引用回复"], ["select", "选择文字"]];
    if (isMine(b)) acts.push(["edit", "编辑后重发"]);
    sheet.querySelector(".mx-sheet-acts").innerHTML = acts.map(function (a) { return '<button type="button" data-a="' + a[0] + '">' + a[1] + "</button>"; }).join("");
    sheet.querySelector(".mx-sheet-who").textContent = senderOf(b);
    sheet.querySelector(".mx-sheet-time").textContent = timeOf(b);
    sheet.querySelector(".mx-sheet-prev").textContent = quoteLine(textOf(b)).slice(0, 120);
    b.classList.add("mx-pressed");
    sheet.classList.add("on");
    var first = sheet.querySelector(".mx-sheet-acts button"); first && first.focus({ preventScroll: true });
  }
  function closeSheet() {
    if (!sheet) return; sheet.classList.remove("on");
    if (sheetBubble) sheetBubble.classList.remove("mx-pressed");
    sheetBubble = null;
  }
  function selectText(b) {
    try { var r = doc.createRange(); r.selectNodeContents(b); var s = getSelection(); s.removeAllRanges(); s.addRange(r); } catch (e) {}
  }
  function editResend(b) {
    var ta = $(SEL_TEXTAREA); if (!ta || ta.disabled) { toast("当前不能发送", false); return; }
    cancelReply(true);
    writeTA(ta, textOf(b));
    ta.focus(); ta.setSelectionRange(ta.value.length, ta.value.length);
    toast("已放进输入框，改好后发送");
  }

  // ---------- 触摸：长按 + 右滑回复 ----------
  // 在 window 捕获阶段接管气泡上的 touchstart：原面板的"长按即复制"会被操作面板替代（面板第一项就是复制）。
  var g = null, LONG = 420, SWIPE = 64;
  function inHScroll(el, stop) {
    for (; el && el !== stop; el = el.parentElement) {
      if (el.tagName === "PRE" || el.tagName === "TABLE") return true;
      if (el.scrollWidth > el.clientWidth + 2) { var ox = getComputedStyle(el).overflowX; if (ox === "auto" || ox === "scroll") return true; }
    }
    return false;
  }
  window.addEventListener("touchstart", function (e) {
    if (e.touches.length !== 1) { g = null; return; }
    var b = closest(e.target, SEL_BUBBLE); if (!b || closest(e.target, "a,button,input,textarea,summary")) { g = null; return; }
    e.stopImmediatePropagation(); // 不让原来的 500ms 长按复制再触发一次
    var t = e.touches[0];
    g = { b: b, x: t.clientX, y: t.clientY, dx: 0, swipe: false, h: inHScroll(e.target, b), timer: setTimeout(function () {
      if (g && !g.swipe) { var bb = g.b; g = null; vibrate(12); var s = getSelection(); s && s.removeAllRanges(); openSheet(bb); }
    }, LONG) };
  }, { capture: true, passive: true });
  window.addEventListener("touchmove", function (e) {
    if (!g) return;
    var t = e.touches[0], dx = t.clientX - g.x, dy = t.clientY - g.y;
    if (!g.swipe) {
      if (Math.abs(dx) > 8 || Math.abs(dy) > 8) clearTimeout(g.timer);
      if (!g.h && dx > 12 && Math.abs(dx) > Math.abs(dy) * 1.6) { g.swipe = true; g.b.classList.add("mx-swiping"); }
      else if (Math.abs(dy) > 10) { endG(); return; }
    }
    if (g.swipe) {
      g.dx = Math.max(0, Math.min(dx, 96));
      g.b.style.transform = "translateX(" + g.dx + "px)";
      if (g.dx >= SWIPE && !g.armed) { g.armed = true; vibrate(8); g.b.classList.add("mx-armed"); }
      if (g.dx < SWIPE && g.armed) { g.armed = false; g.b.classList.remove("mx-armed"); }
    }
  }, { capture: true, passive: true });
  function endG() {
    if (!g) return; clearTimeout(g.timer);
    var b = g.b, fire = g.swipe && g.dx >= SWIPE;
    if (g.swipe) { b.style.transition = "transform .18s ease"; b.style.transform = ""; setTimeout(function () { b.style.transition = ""; b.classList.remove("mx-swiping", "mx-armed"); }, 200); }
    g = null; if (fire) startReply(b);
  }
  window.addEventListener("touchend", endG, { capture: true, passive: true });
  window.addEventListener("touchcancel", endG, { capture: true, passive: true });
  // 长按时阻止系统菜单（iOS 放大镜 / Android 文本选择）抢先弹出；选择文字走面板里的"选择文字"
  doc.addEventListener("contextmenu", function (e) { if (coarse && closest(e.target, SEL_BUBBLE)) e.preventDefault(); }, true);
  // 桌面：右键气泡也能打开操作面板（按住 Shift 右键保留浏览器原生菜单）
  if (!coarse) doc.addEventListener("contextmenu", function (e) {
    var b = closest(e.target, SEL_BUBBLE); if (!b || e.shiftKey || String(getSelection())) return;
    e.preventDefault(); openSheet(b);
  });

  // ---------- 代码块复制按钮 ----------
  function decoratePre(pre) {
    if (pre.__mx || !closest(pre, ".msg-in")) return;
    // 面板自带代码块组件（文件预览/代码卡片）已有"复制这段代码"按钮的，不重复加
    var par = pre.parentElement;
    if (par && par.querySelector('button[aria-label*="复制"]')) { pre.__mx = 1; return; }
    var text = (pre.innerText || "").trim(); if (!text) return;
    pre.__mx = 1;
    var wrap = doc.createElement("div"); wrap.className = "mx-code";
    pre.parentNode.insertBefore(wrap, pre);
    var bar = doc.createElement("div"); bar.className = "mx-code-bar";
    var code = pre.querySelector("code"), m = code && /(?:language|lang)-([\w+#-]+)/.exec(code.className || "");
    var lab = doc.createElement("span"); lab.textContent = m ? m[1] : "代码";
    var btn = doc.createElement("button"); btn.type = "button"; btn.className = "mx-code-copy"; btn.textContent = "复制"; btn.setAttribute("aria-label", "复制代码");
    bar.appendChild(lab); bar.appendChild(btn); wrap.appendChild(bar); wrap.appendChild(pre);
    btn.addEventListener("click", function (e) {
      e.stopPropagation();
      copy((pre.innerText || "").replace(/\n$/, ""), "代码").then(function (ok) {
        if (!ok) return; btn.textContent = "✓ 已复制"; btn.classList.add("ok");
        setTimeout(function () { btn.textContent = "复制"; btn.classList.remove("ok"); }, 1500);
      });
    });
  }

  // ---------- 输入框 & 键盘 ----------
  var vv = window.visualViewport, kb = false;
  function onVV() {
    if (!vv) return;
    var gap = window.innerHeight - vv.height;
    var open = gap > 120 && doc.activeElement && doc.activeElement.tagName === "TEXTAREA";
    // iOS Safari 不支持 interactive-widget=resizes-content，键盘弹出时布局视口不缩：手动把根高度收到可视区
    if (open) { root.style.setProperty("--mx-vvh", vv.height + "px"); root.classList.add("mx-kb"); if (window.scrollY) window.scrollTo(0, 0); }
    else if (kb) { root.classList.remove("mx-kb"); root.style.removeProperty("--mx-vvh"); }
    if (open !== kb) { kb = open; var l = listOf($(SEL_TEXTAREA)); if (open && l && l.__mxStick) setTimeout(function () { toBottom(l); }, 30); }
  }
  if (vv && coarse) { vv.addEventListener("resize", onVV); vv.addEventListener("scroll", function () { if (kb && window.scrollY) window.scrollTo(0, 0); }); }
  doc.addEventListener("focusin", function (e) {
    if (!e.target.matches || !e.target.matches(SEL_TEXTAREA)) return;
    var l = listOf(e.target) || $(SEL_LIST + ".h-full");
    if (!l) { var all = doc.querySelectorAll(SEL_LIST); l = all[all.length - 1]; }
    if (l) { l.__mxStick = true; toBottom(l); setTimeout(function () { toBottom(l); }, 320); }
    if (coarse) setTimeout(onVV, 350);
  });
  doc.addEventListener("focusout", function (e) { if (e.target.matches && e.target.matches(SEL_TEXTAREA)) setTimeout(onVV, 100); });
  // 发出去之后（输入框被清空）收起引用条
  doc.addEventListener("input", function (e) {
    if (!reply || !e.target.matches || !e.target.matches(SEL_TEXTAREA)) return;
    if (e.target.value.indexOf(reply.prefix.split("\n")[0]) !== 0) { reply = null; barEl && barEl.remove(); }
  }, true);

  // ---------- 气泡里的引用：把"> 回复 X：摘要"渲染成可点的引用块 ----------
  var QRE = /^> 回复 (.{1,40}?)：(.*)\n\n?/;
  function findSource(snip, self) {
    var key = snip.replace(/…$/, "").slice(0, 40); if (!key) return null;
    var bs = doc.querySelectorAll(SEL_BUBBLE);
    for (var i = bs.length - 1; i >= 0; i--) {
      if (bs[i] === self) continue;
      if (quoteLine(textOf(bs[i])).indexOf(key) === 0) return bs[i];
    }
    return null;
  }
  function renderQuote(b) {
    var tn = b.firstChild;
    while (tn && tn.nodeType === 1 && tn.classList.contains("mx-q")) tn = tn.nextSibling;
    if (!tn || tn.nodeType !== 3) return;
    var m = QRE.exec(tn.data); if (!m) return;
    // 只改 React 文本节点的内容，不增删 React 管的节点；React 若重写文本，观察器会再处理一次
    tn.data = tn.data.slice(m[0].length);
    var q = b.querySelector(":scope > .mx-q");
    if (!q) { q = doc.createElement("span"); q.className = "mx-q"; q.setAttribute("role", "button"); q.tabIndex = 0; b.insertBefore(q, tn); }
    q.innerHTML = '<b></b><span></span>';
    q.firstChild.textContent = m[1]; q.lastChild.textContent = m[2];
    q.onclick = function (e) { e.stopPropagation(); var src = findSource(m[2], b); src ? jumpTo(src) : toast("原消息不在当前列表", false); };
  }

  // ---------- 观察 DOM：新代码块、引用条保持在位、输入框被清空 ----------
  var pend = false;
  function scan() {
    pend = false;
    var pres = doc.querySelectorAll(".msg-in pre"); for (var i = 0; i < pres.length; i++) decoratePre(pres[i]);
    var mine = doc.querySelectorAll('[data-sender="me"] .rounded-2xl.select-text'); for (var j = 0; j < mine.length; j++) renderQuote(mine[j]);
    if (reply) {
      var ta = $(SEL_TEXTAREA);
      if (!ta || ta.value.indexOf(reply.prefix.split("\n")[0]) !== 0) { reply = null; barEl && barEl.remove(); }
      else placeBar();
    }
  }
  new MutationObserver(function () { if (!pend) { pend = true; requestAnimationFrame(scan); } })
    .observe(doc.body, { childList: true, subtree: true, characterData: true });
  // React 受控 textarea 发送后被代码清空不会触发 input 事件，轮询兜底（只在有引用时）
  setInterval(function () { if (reply) scan(); }, 600);
  scan();
})();
