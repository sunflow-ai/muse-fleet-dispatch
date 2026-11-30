import { test, expect, browserApi, open, freshThread, mkMachine } from "./fx";

test.describe("会话：消息卡片体系", () => {
  test("富内容会话渲染全部卡片类型，未知类型安全降级", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/t/" + srv.ids.rich);
    const log = page.getByRole("log", { name: "会话消息" });
    await expect(log.getByText("[测试] 例行巡检：看看磁盘和内存")).toBeVisible();
    await expect(log.getByRole("table").first()).toBeVisible();
    await expect(log.getByText("Grafana 面板")).toBeVisible();
    await expect(log.getByText("机器信息")).toBeVisible();
    await expect(log.getByText("/data 超过 80%，建议清理旧日志")).toBeVisible();
    await expect(log.getByText("子步骤")).toBeVisible();
    await expect(log.getByText("清理计划")).toBeVisible();
    // 未知 type：一行提示，点开看原始 JSON
    const unk = log.getByText(/mystery_widget/);
    await expect(unk).toBeVisible();
    await log.getByRole("button", { name: /看原始数据/ }).click();
    await expect(log.getByText('"foo"', { exact: false })).toBeVisible();
    // 摘要默认折叠（长文）→ 展开
    await log.getByRole("button", { name: /巡检摘要/ }).click();
    await expect(log.getByText("细节第 29 条")).toBeVisible();
    // 超长代码默认折叠 24 行 → 展开全部
    await expect(log.getByText("line 0030")).toHaveCount(0);
    await log.getByRole("button", { name: /展开全部 400 行/ }).click();
    await expect(log.getByText("line 0399", { exact: false })).toBeVisible();
    // 来源标识：机器名 / Hark 中继 / 委托
    await expect(log.getByText(/Hark · 经 主力机 浏览器中继/)).toBeVisible();
    await expect(log.getByText("委托 → muse-3")).toBeVisible();
    await expect(log.getByText(/Hark 回复 · 经 主力机/)).toBeVisible();
    // 特殊字符原样显示（不当 HTML 执行）
    await expect(log.getByText("再看下内存 🙏 <b>不要</b>改任何东西 & 引号\"'")).toBeVisible();
  });

  test("代码复制（含 http 非安全上下文降级）与整段复制、导出 Markdown", async ({ page, srv, errs, context }) => {
    void errs;
    await context.grantPermissions(["clipboard-read", "clipboard-write"]);
    await open(page, srv, "#/t/" + srv.ids.rich);
    await page.getByRole("button", { name: "复制这段代码" }).first().click();
    await expect(page.getByText("已复制代码")).toBeVisible();
    const dl = page.waitForEvent("download");
    await page.getByRole("button", { name: "更多操作" }).click();
    await page.getByRole("menuitem", { name: "导出 Markdown" }).click();
    const d = await dl;
    expect(d.suggestedFilename()).toMatch(/^dispatch-.*\.md$/);
    await page.getByRole("button", { name: "复制整段会话" }).click();
    await expect(page.getByText(/整段会话已复制|浏览器不允许自动复制/)).toBeVisible();
  });

  test("Markdown / 原文切换", async ({ page, srv, errs }) => {
    void errs;
    await open(page, srv, "#/t/" + srv.ids.rich);
    const log = page.getByRole("log");
    await expect(log.locator("strong", { hasText: "82%" }).first()).toBeVisible();
    await page.getByRole("button", { name: /看原文/ }).click();
    await expect(log.getByText("**82%**", { exact: false }).first()).toBeVisible();
    await page.getByRole("button", { name: /按 Markdown 渲染/ }).click();
  });

  test("续聊在同一会话：在线 agent 会话内直达、Enter 发送 / Shift+Enter 换行、快速连发保持顺序", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "chat-box");
    const tid = await freshThread(request, srv, "chat-box", "[测试] 续聊用例");
    await a.claim();
    await a.wait(tid);
    await open(page, srv, "#/t/" + tid);
    const box = page.getByRole("textbox", { name: /继续和/ });
    await box.fill("第一行");
    await box.press("Shift+Enter");
    await box.pressSequentially("第二行");
    await expect(box).toHaveValue("第一行\n第二行");
    await box.press("Enter");
    for (const n of [1, 2, 3, 4, 5]) { await box.fill("连发 " + n); await box.press("Enter"); }
    const log = page.getByRole("log");
    await expect(log.getByText("连发 5")).toBeVisible();
    // 服务端顺序 = 发送顺序（页面上的「连发 5」先是乐观气泡，服务端串行落库，轮询等它写完）
    const b = await browserApi(request, srv);
    await expect.poll(async () => {
      const th = await b.get("/threads/" + tid);
      return th.tasks.flatMap((t: { events: { kind: string; text: string }[] }) => t.events.filter((e) => e.kind === "user").map((e) => e.text));
    }, { timeout: 10000 }).toEqual(["第一行\n第二行", "连发 1", "连发 2", "连发 3", "连发 4", "连发 5"]);
    // 乐观气泡与服务端回推不重复
    await expect(log.getByText("连发 5", { exact: true })).toHaveCount(1);
    // agent 读到后回执变「已读」，回复实时流进来
    await a.wait(tid);
    await a.reply(tid, "收到 **5** 条");
    await expect(log.getByText("收到")).toBeVisible();
    await expect(log.getByText(/已读 · 进行中|已领取/).last()).toBeVisible();
    // 输入法组合中按 Enter 不发送
    await box.focus();
    await page.evaluate(() => {
      const el = document.activeElement as HTMLTextAreaElement;
      el.dispatchEvent(new CompositionEvent("compositionstart", { bubbles: true }));
    });
    await box.pressSequentially("pinyin");
    await box.press("Enter");
    await expect(box).toHaveValue(/pinyin/);
    await page.evaluate(() => (document.activeElement as HTMLElement).dispatchEvent(new CompositionEvent("compositionend", { bubbles: true })));
    await box.fill("");
  });

  test("发送失败可重试 / 放回输入框 / 丢弃；超长消息拦截", async ({ page, srv, request, errs }) => {
    void errs;
    await mkMachine(request, srv, "fail-box");
    const tid = await freshThread(request, srv, "fail-box", "[测试] 失败重试");
    await open(page, srv, "#/t/" + tid);
    let fail = true;
    await page.route("**/threads/*/messages", (r) => (fail ? r.abort("connectionreset") : r.continue()));
    const box = page.getByRole("textbox", { name: /继续和/ });
    await box.fill("会失败的消息");
    await box.press("Enter");
    await expect(page.getByRole("alert").getByText(/发送失败/)).toBeVisible({ timeout: 15000 });
    fail = false;
    await page.getByRole("button", { name: "重试" }).click();
    await expect(page.getByRole("alert")).toHaveCount(0);
    await expect(page.getByRole("log").getByText("会失败的消息")).toBeVisible();
    // 放回输入框
    fail = true;
    await box.fill("放回去");
    await box.press("Enter");
    await expect(page.getByRole("alert").getByText(/发送失败/)).toBeVisible({ timeout: 15000 });
    await page.getByRole("button", { name: "放回输入框" }).click();
    await expect(box).toHaveValue("放回去");
    await box.fill("丢掉");
    await box.press("Enter");
    await expect(page.getByRole("alert").getByText(/发送失败/)).toBeVisible({ timeout: 15000 });
    await page.getByRole("button", { name: "丢弃" }).click();
    await expect(page.getByRole("alert")).toHaveCount(0);
    // 超长：> 8000 字不让发
    await box.fill("长".repeat(8001));
    await expect(page.getByText(/上限 8000/)).toBeVisible();
    await expect(page.getByRole("button", { name: "发送" })).toBeDisabled();
  });

  test("超长回复与超长代码、emoji 与特殊字符", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "long-box");
    const tid = await freshThread(request, srv, "long-box", "[测试] 超长 🚀 <script>alert(1)</script> &amp; ‮RTL");
    await a.claim();
    const long = Array.from({ length: 300 }, (_, i) => `第 ${i} 段：` + "很长的内容".repeat(4)).join("\n\n").slice(0, 7990);
    await a.reply(tid, long);
    await a.reply(tid, "```python\n" + Array.from({ length: 2000 }, (_, i) => `print(${i})  # ${"x".repeat(i % 50)}`).join("\n").slice(0, 7900) + "\n```");
    await a.reply(tid, "emoji 👨‍👩‍👧‍👦🏳️‍🌈 零宽\u200b字符 <img src=x onerror=alert(1)> `<b>`");
    await open(page, srv, "#/t/" + tid);
    const log = page.getByRole("log");
    await expect(log.getByText("<script>alert(1)</script>", { exact: false })).toBeVisible();
    await expect(log.getByText(/👨‍👩‍👧‍👦/)).toBeVisible();
    await expect(log.getByText("第 0 段", { exact: false })).toBeVisible();
    await expect(log.getByRole("button", { name: /展开全部/ })).toBeVisible();
    // 没有横向溢出
    const ov = await log.evaluate((el) => el.scrollWidth - el.clientWidth);
    expect(ov).toBeLessThanOrEqual(1);
  });

  test("新会话：模板 + 发送 → 跳到新会话；机器认领后回复实时流入", async ({ page, srv, request, errs }) => {
    void errs;
    const a = await mkMachine(request, srv, "new-box");
    await open(page, srv, "#/m/new-box/new");
    await page.getByRole("button", { name: "例行巡检" }).click();
    const box = page.getByRole("textbox", { name: /给 new-box 的任务/ });
    await expect(box).toHaveValue(/例行巡检/);
    await box.fill("[测试] 回复 ok 即可 · 新会话");
    await box.press("Enter");
    await expect(page).toHaveURL(/#\/t\/tsk_/);
    const tid = decodeURIComponent(page.url().split("#/t/")[1] as string);
    await expect(page.getByText(/排队中 · 等 new-box 来认领/)).toBeVisible();
    const c = await a.claim();
    expect((c.task as { id: string }).id).toBe(tid);
    await a.reply(tid, "ok");
    await a.complete(tid, "done", "回复了 ok");
    await expect(page.getByRole("log").getByText("回复了 ok").first()).toBeVisible();
    await expect(page.getByText("已完成").first()).toBeVisible();
  });

  test("取消与重试", async ({ page, srv, request, errs }) => {
    void errs;
    const tid = await freshThread(request, srv, "agent-zeta", "[测试] 取消重试");
    await open(page, srv, "#/t/" + tid);
    await page.getByRole("button", { name: "取消", exact: true }).click();
    await page.getByRole("dialog").getByRole("button", { name: "取消任务" }).click();
    await expect(page.getByText("已请求取消")).toBeVisible();
    await expect(page.getByRole("button", { name: "重试" })).toBeVisible({ timeout: 10000 });
    await page.getByRole("button", { name: "重试" }).click();
    await expect(page.getByText("已放回队列")).toBeVisible();
  });
});
