// 机器的 Hark 账号：左侧列表 / 总览机器卡 / 机器详情显示一行（过长省略 + title 全文）、未上报占位、详情里手填/清除（走登录+CSRF 的浏览器接口）、坏邮箱前端拦截。
import { screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { harkTitle, relayInfo } from "./HarkAccount";
import { machine } from "@/test/data";

const LONG = "a-very-long-hark-account-name-for-testing-ellipsis@some-really-long-domain-example.com";

function setup() {
  const s = install();
  const ms = s.machines.machines;
  ms.find((m) => m.id === "muse-3")!.hark_account = LONG;
  ms.find((m) => m.id === "muse-3")!.hark_account_src = "agent";
  ms.find((m) => m.id === "muse-3")!.hark_account_at = "Fri 2026-11-06 5:40 PM CST (UTC+08:00)";
  for (const m of ms) if (m.id !== "muse-3") { m.hark_account = null; m.hark_account_src = null; }
  return s;
}

describe("Hark 账号", () => {
  it("左侧机器列表与总览机器卡：已上报显示邮箱（单行省略、title 带来源），未上报显示占位", async () => {
    const s = setup();
    renderApp("/", s);
    await screen.findAllByText("总览");
    await waitFor(() => expect(screen.getAllByTestId("hark-account").filter((l) => l.textContent?.includes(LONG)).length).toBeGreaterThanOrEqual(2)); // 左侧列表 + 总览卡
    const lines = screen.getAllByTestId("hark-account");
    const long = lines.filter((l) => l.textContent?.includes(LONG));
    for (const l of long) {
      expect(l.firstElementChild!.className).toMatch(/\btruncate\b/); // 账号省略，状态不省略
      expect(l.getAttribute("title")).toContain(LONG);
      expect(l.getAttribute("title")).toContain("机器上报");
    }
    expect(lines.every((l) => l.textContent !== "Hark：未上报")).toBe(true);
    // 绝不出现 token 字样
    for (const l of lines) expect((l.getAttribute("title") ?? "") + l.textContent).not.toMatch(/token|令牌/i);
  });

  it("机器详情：手填 → 走 /hark_account；坏邮箱前端拦截；清除", async () => {
    const user = userEvent.setup();
    const s = setup();
    renderApp("/m/hatch/info", s);
    const main = await screen.findByRole("heading", { level: 1 });
    expect(main).toBeInTheDocument();
    expect(within(main.parentElement!).queryByTestId("hark-account")).toBeNull();
    await user.click(screen.getByRole("button", { name: /填写 Hark 账号/ }));
    const box = await screen.findByRole("textbox", { name: "Hark 账号邮箱" });
    await user.type(box, "hatch:abc");
    await user.click(screen.getByRole("button", { name: "保存" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("要填 Hark 账号邮箱");
    expect(s.posts(/\/hark_account$/)).toHaveLength(0);
    await user.clear(box);
    await user.type(box, "agent-beta@example.com");
    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(s.posts(/\/machines\/hatch\/hark_account$/)[0]!.body).toEqual({ hark_account: "agent-beta@example.com" }));
    await waitFor(() => expect(screen.getAllByTestId("hark-account").some((l) => l.textContent?.includes("agent-beta@example.com"))).toBe(true));
    await user.click(screen.getByRole("button", { name: /改 Hark 账号/ }));
    await user.click(await screen.findByRole("button", { name: "清除" }));
    await waitFor(() => expect(s.posts(/\/machines\/hatch\/hark_account$/)[1]!.body).toEqual({ hark_account: "" }));
  });

  it("服务端拒绝时提示失败、不关对话框；取消关闭", async () => {
    const user = userEvent.setup();
    const s = setup();
    s.fail["/machines/hatch/hark_account"] = { status: 400, body: { error: "hark_account 要填 Hark 账号邮箱" }, times: 1 };
    renderApp("/m/hatch/info", s);
    await user.click(await screen.findByRole("button", { name: /填写 Hark 账号/ }));
    const box = await screen.findByRole("textbox", { name: "Hark 账号邮箱" });
    await user.type(box, "x@y.co");
    await user.click(screen.getByRole("button", { name: "保存" }));
    await waitFor(() => expect(s.posts(/\/hark_account$/)).toHaveLength(1));
    expect(screen.getByRole("textbox", { name: "Hark 账号邮箱" })).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "取消" }));
    await waitFor(() => expect(screen.queryByRole("textbox", { name: "Hark 账号邮箱" })).toBeNull());
  });

  it("title 文案：来源与时间", () => {
    expect(harkTitle(machine({ id: "x" }))).toContain("还没上报");
    expect(harkTitle(machine({ id: "x", hark_account: "a@b.co", hark_account_src: "relay" }))).toBe("Hark 账号：a@b.co · Hark 中继回填");
    expect(harkTitle(machine({ id: "x", hark_account: "a@b.co", hark_account_src: "user" }))).toContain("手动填写");
    expect(harkTitle(machine({ id: "x", hark_account: "a@b.co", hark_account_src: null }))).toBe("Hark 账号：a@b.co");
  });

  it("未注册机器不显示 Hark 行", async () => {
    const s = setup();
    renderApp("/", s);
    await screen.findAllByText("总览");
    const reg = s.machines.machines.filter((m) => m.registered).length;
    const lines = await screen.findAllByTestId("hark-account");
    // 左侧列表 + 总览卡，各最多一行/台
    expect(lines.length).toBeLessThanOrEqual(reg * 2);
    void within;
  });

  it("机器卡一行「Hark：账号（可中继本机 / 主账号需确认 / 未上报）」：列表 + 总览卡（SOP §C.0 v1.2.0）", async () => {
    const s = setup();
    const ms = s.machines.machines;
    const hatch = ms.find((m) => m.id === "hatch")!;
    hatch.hark_account = "agent-hark@example.com"; hatch.hark_relay_ok = true; hatch.hark_relay_status = "own"; hatch.hark_relay_reason = "独立 Hark 账号，可中继本机";
    const m3 = ms.find((m) => m.id === "muse-3")!;
    m3.hark_account = "agent-beta@example.com"; m3.hark_relay_ok = false; m3.hark_relay_status = "main_confirm"; m3.hark_relay_reason = "Hark 登录的是用户主账号，需用户确认";
    renderApp("/", s);
    await screen.findAllByText("总览");
    await waitFor(() => expect(screen.getAllByTestId("hark-account").filter((l) => l.dataset.relay === "own").length).toBeGreaterThanOrEqual(2));
    const lines = screen.getAllByTestId("hark-account");
    expect(lines.some((l) => l.textContent === "Hark：agent-hark@example.com（可中继本机）")).toBe(true);
    expect(lines.some((l) => l.textContent === "Hark：agent-hark@example.com⚡")).toBe(true); // 左侧窄列表换符号更清爽
    expect(lines.some((l) => l.textContent === "Hark：agent-beta@example.com（需确认）")).toBe(true);
    const main = lines.filter((l) => l.dataset.relay === "main_confirm").find((l) => !l.closest("[data-mrow]"))!;
    expect(main.textContent).toBe("Hark：agent-beta@example.com（主账号需确认）");
    expect(main.getAttribute("title")).toContain("先发决策卡问你");
    expect(within(main).getByTestId("relay-status").className).toMatch(/text-warn-ink/);
    expect(lines.every((l) => l.textContent !== "Hark：未上报")).toBe(true);
    // 改派相关文案彻底去掉
    expect(document.body.textContent).not.toMatch(/改派|可接中继|不可接/);
    expect(screen.queryByTestId("relay-pill")).toBeNull();
    expect(screen.queryByTestId("relay-tag")).toBeNull();
  });

  it("relayInfo：新字段优先；老服务端按 ok/原因推断；推断不出不显示", () => {
    expect(relayInfo(machine({ id: "x" }))!.status).toBe("unreported");
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co" }))).toBeNull();
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co", hark_relay_ok: true }))!.label).toBe("可中继本机");
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co", hark_relay_ok: false, hark_relay_reason: "Hark 登录的是用户主账号" }))!.label).toBe("主账号需确认");
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co", hark_relay_ok: false, hark_relay_reason: "不在可接中继名单" }))).toBeNull();
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co", hark_relay_status: "disabled" }))!).toMatchObject({ label: "已禁用", short: "已禁用", tone: "faint" });
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co", hark_relay_status: "main_allowed" }))!).toMatchObject({ label: "主账号·已允许", short: "可中继", tone: "ok" });
    expect(relayInfo(machine({ id: "x", hark_account: "a@b.co", hark_relay_status: "bogus" as never }))).toBeNull();
  });

  it("详情页：Hark 行带状态；已禁用为浅色", async () => {
    const s = setup();
    const h = s.machines.machines.find((m) => m.id === "hatch")!;
    h.hark_account = "agent-hark@example.com"; h.hark_relay_status = "disabled"; h.hark_relay_ok = false;
    renderApp("/m/hatch/info", s);
    await screen.findByRole("heading", { level: 1 });
    const l = screen.getAllByTestId("hark-account").find((x) => x.dataset.relay === "disabled")!;
    expect(l).toHaveTextContent("Hark：agent-hark@example.com（已禁用）");
    expect(within(l).getByTestId("relay-status").className).toMatch(/text-faint/);
    expect(l.getAttribute("title")).toContain("手动禁用");
  });
});
