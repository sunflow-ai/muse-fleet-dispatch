import { describe, expect, it, vi } from "vitest";
import { render, screen } from "@testing-library/react";
import { BoxDeadlineBar } from "./BoxDeadlineBar";
import { useInstaboxFleet } from "@/data/queries";
import type { InstaboxFleet } from "@/lib/types";

vi.mock("@/data/queries", () => ({ useInstaboxFleet: vi.fn() }));

const mockFleet = vi.mocked(useInstaboxFleet);

const fleet = (remainingSec: number | null, state = "running"): InstaboxFleet => ({
  success: true,
  updated_at: "11-17 21:00:00",
  state_file: { path: "~/instabox-keepalive/rhythm-state.json", age_sec: 30, ok: true },
  warning: null,
  boxes: [
    {
      id: "edge-box-3",
      state: state as "running",
      state_label: "运行中",
      run_started_at: "11-17 19:18",
      max_run_min: 120,
      deadline: "11-17 21:18",
      remaining_sec: remainingSec,
      elapsed_sec: 6601,
      progress: 0.9,
      cooldown_until: null,
      cooldown_remaining_sec: null,
      last_decision: null,
      accounts: [
        { id: "agent-zeta", ok: true, logged_in: true, busy: false },
        { id: "agent-epsilon", ok: true, logged_in: true, busy: false },
      ],
    },
  ],
});

const mockReturn = (data: InstaboxFleet) =>
  mockFleet.mockReturnValue({
    data,
    dataUpdatedAt: Date.now(),
  } as unknown as ReturnType<typeof useInstaboxFleet>);

describe("BoxDeadlineBar", () => {
  it("剩余不足 10 分钟时显示倒计时", () => {
    mockReturn(fleet(599));
    render(<BoxDeadlineBar machineId="agent-zeta" />);
    expect(screen.getByTestId("box-deadline-bar")).toBeInTheDocument();
    expect(screen.getByText("9分59秒")).toBeInTheDocument();
    expect(screen.getByText(/调度器即将自动暂停换轮/)).toBeInTheDocument();
  });
  it("剩余超过 10 分钟不渲染", () => {
    mockReturn(fleet(3600));
    render(<BoxDeadlineBar machineId="agent-zeta" />);
    expect(screen.queryByTestId("box-deadline-bar")).toBeNull();
  });
  it("controller 本机账号（无盒子）不渲染", () => {
    mockReturn(fleet(599));
    render(<BoxDeadlineBar machineId="agent-alpha" />);
    expect(screen.queryByTestId("box-deadline-bar")).toBeNull();
  });
  it("盒子暂停时不渲染", () => {
    mockReturn(fleet(599, "paused"));
    render(<BoxDeadlineBar machineId="agent-zeta" />);
    expect(screen.queryByTestId("box-deadline-bar")).toBeNull();
  });
});
