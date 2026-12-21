import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { AppRow, WardenApi } from "../../../shared/api";
import { ApiProvider } from "../api";
import { clock } from "../format";
import { failed, fakeApi, NOW, ok, sampleSession, sampleStatus } from "../test/fakeApi";
import { StatusScreen } from "./Status";

function row(over: Partial<AppRow> & Pick<AppRow, "key" | "name">): AppRow {
  return {
    kind: "app",
    focused: false,
    title: null,
    cpu_pct: 1,
    gpu_pct: null,
    rss_mb: 50,
    is_game_likely: false,
    verdict: "on",
    source: "rule",
    reason: "a terminal",
    offtask_since: null,
    strikes: 0,
    rung: null,
    frozen: false,
    pass_until: null,
    ...over,
  };
}

const APPS: AppRow[] = [
  row({ key: "app-foot.scope", name: "foot", focused: true }),
  row({
    key: "app-discord.scope",
    name: "discord",
    verdict: "off",
    source: "agent",
    reason: "chat, not the worksheet",
    offtask_since: NOW - 30,
  }),
  row({
    key: "app-steam.scope",
    name: "steam",
    verdict: "off",
    source: "profile",
    reason: "forbidden in this task's profile",
    offtask_since: NOW - 120,
    strikes: 2,
    rung: "freeze",
    frozen: true,
  }),
  row({ key: "www.youtube.com", name: "www.youtube.com", kind: "site", pass_until: NOW + 600 }),
];

function show(api: WardenApi, go = vi.fn()) {
  render(
    <ApiProvider api={api}>
      <StatusScreen arg={null} go={go} />
    </ApiProvider>,
  );
  return go;
}

describe("StatusScreen", () => {
  it("says Warden isn't running, and recovers when it's back", async () => {
    let up = false;
    const api = fakeApi({
      status: async () => (up ? ok(sampleStatus()) : failed("no daemon", true)),
    });
    show(api);
    expect(await screen.findByText("Warden isn't running.")).toBeInTheDocument();
    up = true;
    expect(await screen.findByText("No session.", {}, { timeout: 2500 })).toBeInTheDocument();
    expect(screen.queryByText("Warden isn't running.")).not.toBeInTheDocument();
  });

  it("with no session, says so and offers the Start tab", async () => {
    const go = show(fakeApi({ status: async () => ok(sampleStatus()) }));
    expect(await screen.findByText("No session.")).toBeInTheDocument();
    expect(screen.getByText("Warden is running (pid 4242).")).toBeInTheDocument();
    expect(screen.getByText("Dry run: nothing is acted on.")).toBeInTheDocument();
    expect(screen.getByText("Model: answering (Claude Code).")).toBeInTheDocument();
    expect(screen.getByText("Focus: hyprland")).toBeInTheDocument();
    expect(screen.getByText("Browser extension: connected")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Start a session" }));
    expect(go).toHaveBeenCalledWith("today");
  });

  it("words a live daemon whose model isn't answering", async () => {
    const status = sampleStatus({ dry_run: false });
    status.model = { ...status.model, state: "unavailable", reason: "Claude Code timed out" };
    show(fakeApi({ status: async () => ok(status) }));
    expect(await screen.findByText("Live: Warden acts.")).toBeInTheDocument();
    expect(
      screen.getByText(/^Model: not answering since .* \(Claude Code timed out\)/),
    ).toBeVisible();
  });

  it("shows the session and its apps, blocked and off-task first", async () => {
    const session = sampleSession({
      overrides_used: 1,
      overrides_left: 2,
      blocked: [{ key: "app-steam.scope", name: "steam", status: "frozen", strikes: 2 }],
    });
    const api = fakeApi({
      status: async () => ok(sampleStatus({ session })),
      apps: async () => ok({ sensed_at: NOW - 1, apps: APPS }),
    });
    show(api);
    expect(await screen.findByText("Task: physics worksheet")).toBeInTheDocument();
    expect(screen.getByText(`Time left: 35:00, until ${clock(NOW + 2100)}`)).toBeInTheDocument();
    expect(screen.getByText("2 of 3 overrides left")).toBeInTheDocument();
    await screen.findByText("steam");
    const rows = screen.getAllByRole("row").slice(1);
    expect(rows.map((r) => within(r).getAllByRole("cell")[0]!.textContent)).toEqual([
      "steam",
      "discord",
      "foot",
      "www.youtube.com",
    ]);
    const steam = within(rows[0]!)
      .getAllByRole("cell")
      .map((c) => c.textContent);
    expect(steam).toEqual([
      "steam",
      "",
      "off",
      "profile",
      "forbidden in this task's profile",
      clock(NOW - 120),
      "2",
      "freeze",
      "would be", // a dry run froze nothing
      "",
      "Ask for a pass",
    ]);
    expect(within(rows[2]!).getAllByRole("cell")[1]).toHaveTextContent("yes");
    expect(within(rows[3]!).getAllByRole("cell")[9]).toHaveTextContent(clock(NOW + 600));
    expect(screen.getAllByRole("button", { name: "Ask for a pass" })).toHaveLength(1);
  });

  it("sends a blocked app to the Override tab", async () => {
    const session = sampleSession({
      blocked: [{ key: "app-steam.scope", name: "steam", status: "frozen", strikes: 2 }],
    });
    const go = show(
      fakeApi({
        status: async () => ok(sampleStatus({ session })),
        apps: async () => ok({ sensed_at: NOW - 1, apps: APPS }),
      }),
    );
    await userEvent.click(await screen.findByRole("button", { name: "Ask for a pass" }));
    expect(go).toHaveBeenCalledWith("override", "app-steam.scope");
  });

  it("ends the session with a reason", async () => {
    let session: ReturnType<typeof sampleSession> | null = sampleSession();
    const end = vi.fn(async () => {
      session = null;
      return ok({ stopped: true, status: sampleStatus() });
    });
    const api = fakeApi({
      status: async () => ok(sampleStatus({ session })),
      apps: async () => ok({ sensed_at: NOW - 1, apps: APPS }),
      end,
    });
    show(api);
    await userEvent.click(await screen.findByRole("button", { name: "End session" }));
    const box = screen.getByRole("textbox", { name: "Why are you ending early? (optional)" });
    await userEvent.type(box, "the worksheet is done{Enter}");
    expect(end).toHaveBeenCalledWith("the worksheet is done");
    expect(await screen.findByText('Ended "physics worksheet" (35 min early).')).toBeVisible();
    expect(await screen.findByText("No session.")).toBeInTheDocument();
  });

  it("shows a failed end in one line and changes nothing", async () => {
    const api = fakeApi({
      status: async () => ok(sampleStatus({ session: sampleSession() })),
      apps: async () => ok({ sensed_at: NOW - 1, apps: APPS }),
      end: async () => failed("the daemon did not answer within 5 s"),
    });
    show(api);
    await userEvent.click(await screen.findByRole("button", { name: "End session" }));
    await userEvent.click(screen.getByRole("button", { name: "End session" }));
    expect(api.end).toHaveBeenCalledWith("");
    expect(await screen.findByText("The daemon did not answer within 5 s.")).toBeVisible();
    expect(screen.getByText("Task: physics worksheet")).toBeInTheDocument();
  });

  it("takes a break, shows what is left, and comes back", async () => {
    const counted = { pauses_max: 1, pause_minutes: 5 };
    let session = sampleSession({ ...counted, pauses_used: 0 });
    const pause = vi.fn(async () => {
      session = sampleSession({
        ...counted,
        pauses_used: 1,
        paused_until: NOW + 300,
        ends_at: NOW + 2400,
      });
      return ok(sampleStatus({ session }));
    });
    const resume = vi.fn(async () => {
      session = sampleSession({ ...counted, pauses_used: 1 });
      return ok({ resumed: true, status: sampleStatus({ session }) });
    });
    const api = fakeApi({
      status: async () => ok(sampleStatus({ session, now: NOW })),
      apps: async () => ok({ sensed_at: NOW - 1, apps: APPS }),
      pause,
      resume,
    });
    show(api);
    expect(await screen.findByText("1 of 1 break left")).toBeInTheDocument();
    await userEvent.click(screen.getByRole("button", { name: "Take a 5-min break" }));
    expect(pause).toHaveBeenCalledOnce();
    expect(await screen.findByText("On a 5-min break.")).toBeVisible();
    expect(
      await screen.findByText(new RegExp(`On a break until ${clock(NOW + 300)}`)),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "I'm back" }));
    expect(resume).toHaveBeenCalledOnce();
    expect(await screen.findByText("Back on.")).toBeVisible();
    expect(await screen.findByText("0 of 1 break left")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Take a 5-min break" })).toBeDisabled();
  });

  it("shows a failed apps call in one line", async () => {
    show(
      fakeApi({
        status: async () => ok(sampleStatus({ session: sampleSession() })),
        apps: async () => failed("unknown command: apps"),
      }),
    );
    expect(await screen.findByText("Unknown command: apps.")).toBeInTheDocument();
  });
});
