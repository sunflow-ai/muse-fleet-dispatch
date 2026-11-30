// 舰队区测试：默认假服务端已带 /instabox 路由（fx.instabox，冷却最前、按剩余升序）。
import { describe, expect, it } from "vitest";
import { screen, within } from "@testing-library/react";
import { renderApp } from "@/test/render";
import { install } from "@/test/server";
import { fmtDur } from "./FleetSection";

describe("fmtDur", () => {
  it("null/非法 → —", () => {
    expect(fmtDur(null)).toBe("—");
    expect(fmtDur(undefined)).toBe("—");
    expect(fmtDur(Number.NaN)).toBe("—");
  });
  it("秒 / 分钟（向上取整）/ 小时", () => {
    expect(fmtDur(45)).toBe("45 秒");
    expect(fmtDur(274)).toBe("5 分钟");
    expect(fmtDur(3512)).toBe("59 分钟");
    expect(fmtDur(7200)).toBe("2 小时");
    expect(fmtDur(7500)).toBe("2 小时 5 分");
  });
});

describe("FleetSection（随 Overview 一起渲染）", () => {
  it("四张卡按服务端顺序出现：冷却最前，其次按剩余升序", async () => {
    renderApp("/");
    const cards = await screen.findAllByTestId("fleet-box");
    expect(cards.map((c) => c.getAttribute("data-box-id"))).toEqual(["edge-box-1", "edge-box-3", "bois", "edge-box-4"]);
  });

  it("冷却卡：恢复时间 + 冷却剩余 + 账号不可达（不是已登出）", async () => {
    renderApp("/");
    const cards = await screen.findAllByTestId("fleet-box");
    const box = within(cards[0] as HTMLElement);
    expect(box.getByText("冷却中")).toBeTruthy();
    expect(box.getByText("11-17 00:12")).toBeTruthy();
    expect(box.getByText("32 分钟")).toBeTruthy();
    expect(box.getByText("agent-gamma")).toBeTruthy();
    expect(box.getAllByText("不可达")).toHaveLength(2);
    expect(box.queryByText("已登出")).toBeNull();
  });

  it("运行卡：进度条宽度 + 剩余时间 + 账号已登录", async () => {
    renderApp("/");
    const cards = await screen.findAllByTestId("fleet-box");
    const edge-box-3 = within(cards[1] as HTMLElement);
    const bar = edge-box-3.getByRole("progressbar");
    expect(bar.getAttribute("aria-valuenow")).toBe("98");
    expect(edge-box-3.getByText(/剩余 5 分钟/)).toBeTruthy();
    expect(edge-box-3.getByText("agent-zeta")).toBeTruthy();
    expect(edge-box-3.getAllByText("已登录")).toHaveLength(2);
  });

  it("无 daemon 账号的盒子显示占位文案", async () => {
    renderApp("/");
    const cards = await screen.findAllByTestId("fleet-box");
    expect(within(cards[3] as HTMLElement).getByText("无 daemon 账号")).toBeTruthy();
  });

  it("接口失败时只在本区显示错误框，Overview 其余内容照常渲染", async () => {
    const srv = install();
    srv.fail = { instabox: { status: 500 } };
    renderApp("/", srv);
    expect(await screen.findByText("舰队状态加载失败")).toBeTruthy();
    expect(screen.getByText("重试")).toBeTruthy();
    expect(screen.getByText("机器")).toBeTruthy(); // Overview 左栏照常渲染
  });
});
