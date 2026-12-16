import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { ApiProvider } from "../api";
import { updateStudy } from "../study/store";
import { failed, fakeApi, ok, sampleSession, sampleStatus } from "../test/fakeApi";
import type { WardenApi } from "../../../shared/api";
import { TodayScreen } from "./Today";

function show(api: WardenApi) {
  render(
    <ApiProvider api={api}>
      <TodayScreen arg={null} go={vi.fn()} />
    </ApiProvider>,
  );
}

describe("TodayScreen", () => {
  it("offers to start, and says when Warden isn't running", async () => {
    show(fakeApi({ status: async () => failed("no daemon", true) }));
    expect(await screen.findByText(/Warden isn't running\. Study without it/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Start with Warden" })).toBeVisible();
    expect(screen.getByRole("button", { name: "Study without Warden" })).toBeVisible();
  });

  it("is the session while Warden keeps one", async () => {
    show(fakeApi({ status: async () => ok(sampleStatus({ session: sampleSession() })) }));
    expect(await screen.findByRole("region", { name: "Session" })).toBeVisible();
    expect(screen.getByText("physics worksheet")).toBeVisible();
    expect(screen.getByText("35:00")).toBeVisible();
    expect(screen.queryByRole("button", { name: "Start with Warden" })).not.toBeInTheDocument();
  });

  it("runs the window's own timer and logs it when stopped", async () => {
    const now = Date.now() / 1000;
    updateStudy((d) => ({
      ...d,
      log: [
        {
          id: "a",
          subjectId: null,
          task: "flashcards",
          start: now - 600,
          plannedS: 1500,
          seconds: null,
          warden: null,
        },
      ],
    }));
    show(fakeApi({ status: async () => ok(sampleStatus()) }));
    expect(await screen.findByRole("region", { name: "Timer" })).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Stop and log it" }));
    expect(await screen.findByText(/Logged 10 min of "flashcards"/)).toBeVisible();
    expect(screen.getByRole("button", { name: "Start with Warden" })).toBeVisible();
  });

  it("closes a Warden entry once its session has ended, with the summary's length", async () => {
    const start = sampleStatus().now - 3600;
    updateStudy((d) => ({
      ...d,
      log: [
        {
          id: "w",
          subjectId: null,
          task: "essay",
          start,
          plannedS: 2700,
          seconds: null,
          warden: "old1",
        },
      ],
    }));
    const summary = vi.fn(async () =>
      ok({
        date: null,
        sessions: [{ session_id: "old1", running: false, actual_s: 1500 }],
      } as never),
    );
    show(fakeApi({ status: async () => ok(sampleStatus()), summary }));
    await screen.findByRole("button", { name: "Start with Warden" });
    await vi.waitFor(() => expect(summary).toHaveBeenCalled());
    await screen.findByText("Nothing due. Add assignments and deadlines on the Tasks page.");
    await vi.waitFor(() =>
      expect(
        JSON.parse(window.localStorage.getItem("warden.study.v1") ?? "{}").log[0].seconds,
      ).toBe(1500),
    );
  });
});
