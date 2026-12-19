import { render, screen, waitFor } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { useState } from "react";
import { describe, expect, it, vi } from "vitest";
import type { DevState, WardenApi } from "../../../shared/api";
import { ApiProvider } from "../api";
import { App } from "../App";
import { failed, fakeApi, ok, sampleSession, sampleStatus } from "../test/fakeApi";
import { sampleExplanation } from "../history/samples";
import { DevSuite } from "./DevSuite";

const TOKEN = "Zm9vYmFyYmF6cXV4cXV1eDEyMzQ1Njc4";
const DEV: DevState = {
  config_dry_run: true,
  dry_run: null,
  model: "configured",
  test_session: false,
  effective_dry_run: true,
};

function Harness({ onClose = vi.fn() }: { onClose?: () => void }) {
  const [token, setToken] = useState<string | null>(null);
  return <DevSuite token={token} setToken={setToken} onClose={onClose} />;
}

function show(api: WardenApi, onClose?: () => void) {
  return render(
    <ApiProvider api={api}>
      <Harness onClose={onClose} />
    </ApiProvider>,
  );
}

describe("DevSuite", () => {
  it("asks for the password and lets the daemon judge it", async () => {
    const api = fakeApi({
      status: async () => ok(sampleStatus()),
      devUnlock: async (p) =>
        p === "grief" ? ok({ token: TOKEN, dev: DEV }) : failed("wrong password"),
      devState: async () => ok(DEV),
    });
    show(api);
    const box = await screen.findByLabelText("Password");
    await userEvent.type(box, "nope{Enter}");
    expect(await screen.findByRole("alert")).toHaveTextContent("Wrong password.");
    await userEvent.type(screen.getByLabelText("Password"), "grief{Enter}");
    expect(await screen.findByText("Test sessions: dry run")).toBeVisible();
    expect(api.devUnlock).toHaveBeenLastCalledWith("grief");
  });

  it("is off during a lesson", async () => {
    const api = fakeApi({
      status: async () => ok(sampleStatus({ session: sampleSession({ test: false }) })),
    });
    show(api);
    expect(await screen.findByText(/A lesson is running/)).toBeVisible();
    expect(screen.queryByLabelText("Password")).toBeNull();
  });

  it("shows a lesson's checks and verdicts, read-only, while the rest stays off", async () => {
    const id = "3f2a9c1e";
    const video = "www.youtube.com/watch · Fortnite montage";
    const explain = vi.fn(async () =>
      ok(
        sampleExplanation({
          entries: [
            {
              ts: 1,
              session_id: id,
              kind: "trigger",
              trigger: "focus_change",
              key: "chromium",
              name: "chromium",
              detail: {},
              wake: null,
            },
            {
              ts: 2,
              session_id: id,
              kind: "verdict",
              key: video,
              name: video,
              verdict: "off",
              source: "agent",
              reason: "entertainment, unrelated to CSES",
              scope: "page",
            },
            {
              ts: 3,
              session_id: "another",
              kind: "verdict",
              key: "elsewhere.example",
              name: "elsewhere.example",
              verdict: "on",
              source: "agent",
              reason: "an older session",
              scope: "domain",
            },
          ],
        }),
      ),
    );
    const api = fakeApi({
      status: async () => ok(sampleStatus({ session: sampleSession({ id, test: false }) })),
      explain,
    });
    show(api);
    expect(await screen.findByText(/A lesson is running/)).toBeVisible();
    expect(await screen.findByText(/entertainment, unrelated to CSES/)).toBeVisible();
    expect(screen.queryByText(/an older session/)).toBeNull(); // another session's
    expect(screen.queryByText(/chromium/)).toBeNull(); // focus moves are left out
    expect(screen.queryByLabelText("Password")).toBeNull();
  });

  it("sets test sessions' dry run, starts one and forces a rung", async () => {
    let state = DEV;
    let status = sampleStatus();
    const api = fakeApi({
      status: async () => ok(status),
      devUnlock: async () => ok({ token: TOKEN, dev: state }),
      devState: async () => ok(state),
      devSet: async (_t, s) => {
        state = { ...state, ...s, effective_dry_run: s.dry_run ?? state.config_dry_run };
        return ok(state);
      },
      devStart: async (_t, task, minutes) => {
        status = sampleStatus({
          session: sampleSession({ test: true, task: `[test] ${task}`, minutes }),
        });
        state = { ...state, test_session: true };
        return ok(state);
      },
      apps: async () =>
        ok({
          sensed_at: 1,
          apps: [
            {
              key: "app-steam.scope",
              kind: "app",
              name: "steam",
              focused: false,
              title: null,
              cpu_pct: 1,
              gpu_pct: null,
              rss_mb: 100,
              is_game_likely: true,
              verdict: null,
              source: null,
              reason: null,
              offtask_since: null,
              strikes: 0,
              rung: null,
              frozen: false,
              pass_until: null,
            },
          ],
        }),
      devRung: async () => ok(state),
    });
    show(api);
    await userEvent.type(await screen.findByLabelText("Password"), "grief{Enter}");
    await userEvent.click(await screen.findByLabelText("Live: really act"));
    expect(api.devSet).toHaveBeenCalledWith(TOKEN, { dry_run: false });
    expect(await screen.findByText(/live, Warden acts/)).toBeVisible();

    await userEvent.click(screen.getByRole("button", { name: "Start test session" }));
    expect(api.devStart).toHaveBeenCalledWith(TOKEN, "Try the ladder", 10);
    await userEvent.selectOptions(await screen.findByLabelText("Rung for steam"), "freeze");
    await userEvent.click(screen.getByRole("button", { name: "Send freeze to steam" }));
    expect(api.devRung).toHaveBeenCalledWith(TOKEN, "app-steam.scope", "freeze");
  });

  it("closes on Escape", async () => {
    const onClose = vi.fn();
    show(fakeApi({ status: async () => ok(sampleStatus()) }), onClose);
    await userEvent.keyboard("{Escape}");
    expect(onClose).toHaveBeenCalled();
  });
});

describe("the window", () => {
  it("opens the dev suite only with Ctrl+Shift+D", async () => {
    const api = fakeApi({ status: async () => ok(sampleStatus()) });
    render(
      <ApiProvider api={api}>
        <App />
      </ApiProvider>,
    );
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(screen.queryByText(/dev/i)).toBeNull();
    await userEvent.keyboard("{Control>}{Shift>}D{/Shift}{/Control}");
    await waitFor(() => expect(screen.getByRole("dialog", { name: "Dev suite" })).toBeVisible());
  });
});
