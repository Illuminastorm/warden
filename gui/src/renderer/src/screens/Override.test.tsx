import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type {
  BlockedApp,
  OverrideOpened,
  OverrideReply,
  Result,
  WardenApi,
} from "../../../shared/api";
import { ApiProvider } from "../api";
import { clock } from "../format";
import { failed, fakeApi, NOW, ok, sampleSession, sampleStatus } from "../test/fakeApi";
import { OverrideScreen } from "./Override";

const STEAM: BlockedApp = { key: "app-steam.scope", name: "steam", status: "off-task", strikes: 1 };
const YOUTUBE: BlockedApp = {
  key: "www.youtube.com",
  name: "www.youtube.com",
  status: "frozen",
  strikes: 2,
};

const OPENED: OverrideOpened = {
  id: "c0ffee",
  app: { key: STEAM.key, name: "steam", status: "off-task" },
  overrides_left: 2,
  overrides_max: 3,
  max_minutes: 30,
  max_turns: 6,
  fallback_minutes: 10,
  say_timeout_s: 65,
};

function reply(over: Partial<OverrideReply> = {}): OverrideReply {
  return {
    text: "",
    turn: 1,
    over: false,
    failed: null,
    unreachable: false,
    fallback: 0,
    decision: null,
    ...over,
  };
}

function statusWith(blocked: BlockedApp[]) {
  return async () =>
    ok(sampleStatus({ session: sampleSession({ blocked, overrides_used: 1, overrides_left: 2 }) }));
}

function show(api: WardenApi, arg: string | null = STEAM.key) {
  return render(
    <ApiProvider api={api}>
      <OverrideScreen arg={arg} go={vi.fn()} />
    </ApiProvider>,
  );
}

/** A conversation about steam, opened from the arg, that answers `say` with `answer`. */
function talking(answer: OverrideReply, more: Partial<WardenApi> = {}) {
  return fakeApi({
    status: statusWith([STEAM, YOUTUBE]),
    overrideOpen: async () => ok(OPENED),
    overrideSay: async () => ok(answer),
    overrideClose: async () => ok({ closed: true }),
    ...more,
  });
}

async function say(text: string) {
  const box = await screen.findByRole("textbox", { name: "Why do you need steam?" });
  await userEvent.type(box, `${text}{Enter}`);
}

describe("OverrideScreen", () => {
  it("opens the key it was given at once", async () => {
    const api = talking(reply());
    show(api);
    expect(await screen.findByText("Why do you need steam?")).toBeVisible();
    expect(screen.getByText("2 of 3 overrides left")).toBeVisible();
    expect(screen.getByText("Blocked: steam (off-task, 1 strike)")).toBeVisible();
    expect(api.overrideOpen).toHaveBeenCalledWith(STEAM.key);
    expect(api.overrideOpen).toHaveBeenCalledTimes(1);
  });

  it("lists what's blocked, and opens the one picked", async () => {
    const api = talking(reply());
    show(api, null);
    expect(await screen.findByText("Blocked now")).toBeVisible();
    expect(screen.getByText("frozen, 2 strikes")).toBeVisible();
    expect(api.overrideOpen).not.toHaveBeenCalled();
    await userEvent.click(screen.getAllByRole("button", { name: "Ask for a pass" })[0]!);
    expect(api.overrideOpen).toHaveBeenCalledWith(STEAM.key);
    expect(await screen.findByText("Why do you need steam?")).toBeVisible();
  });

  it("opens the only blocked app at once, as warden override does", async () => {
    const api = talking(reply(), { status: statusWith([STEAM]) });
    show(api, null);
    expect(await screen.findByText("Why do you need steam?")).toBeVisible();
    expect(api.overrideOpen).toHaveBeenCalledWith(STEAM.key);
  });

  it("says when there's no session or nothing blocked", async () => {
    show(fakeApi({ status: async () => ok(sampleStatus()) }), null);
    expect(await screen.findByText("No session is running.")).toBeVisible();
  });

  it("says when nothing is blocked", async () => {
    show(fakeApi({ status: statusWith([]) }), null);
    expect(
      await screen.findByText("Nothing is blocked right now, so there's nothing to override."),
    ).toBeVisible();
  });

  it("says Warden isn't running", async () => {
    show(fakeApi({ status: async () => failed("no daemon", true) }), null);
    expect(await screen.findByText("Warden isn't running.")).toBeVisible();
  });

  it("shows a refused open in one line", async () => {
    const api = fakeApi({
      status: statusWith([STEAM, YOUTUBE]),
      overrideOpen: async () => failed("no overrides left: you've used all 3 this session"),
    });
    show(api);
    expect(
      await screen.findByText("No overrides left: you've used all 3 this session."),
    ).toBeVisible();
    expect(screen.getByText("Blocked now")).toBeVisible();
  });

  it("grants a pass, with Send disabled while waiting", async () => {
    let answer: (r: Result<OverrideReply>) => void = () => {};
    const api = talking(reply(), {
      overrideSay: () => new Promise((resolve) => (answer = resolve)),
    });
    show(api);
    await say("I need the steam workshop page for the physics mod");
    expect(api.overrideSay).toHaveBeenCalledWith(
      "c0ffee",
      "I need the steam workshop page for the physics mod",
    );
    expect(
      screen.getByText("You: I need the steam workshop page for the physics mod"),
    ).toBeVisible();
    expect(screen.getByText("Warden is thinking…")).toBeVisible();
    expect(screen.getByRole("button", { name: "Send" })).toBeDisabled();
    answer(
      ok(
        reply({
          text: "Ten minutes, then back to the worksheet.",
          over: true,
          decision: { action: "grant", minutes: 10, reason: "a workshop page for the task" },
          applied: true,
          pass: { key: STEAM.key, minutes: 10, until: NOW + 600 },
          overrides_left: 1,
        }),
      ),
    );
    expect(
      await screen.findByText("Warden: Ten minutes, then back to the worksheet."),
    ).toBeVisible();
    expect(
      screen.getByText(`Pass: steam for 10 min, until ${clock(NOW + 600)}. 1 override left.`),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: "Send" })).not.toBeInTheDocument();
  });

  it("says why a granted pass wasn't applied", async () => {
    show(
      talking(
        reply({
          over: true,
          decision: { action: "grant", minutes: 10, reason: "fine" },
          applied: false,
          why: "it isn't blocked any more: no pass needed",
        }),
      ),
    );
    await say("please");
    expect(
      await screen.findByText("No pass: it isn't blocked any more: no pass needed."),
    ).toBeVisible();
  });

  it("denies", async () => {
    show(
      talking(
        reply({
          text: "Not during the worksheet.",
          over: true,
          decision: { action: "deny", minutes: null, reason: "games aren't part of the task" },
          applied: true,
        }),
      ),
    );
    await say("just one match");
    expect(await screen.findByText("Denied: games aren't part of the task")).toBeVisible();
    expect(screen.getByText("Nothing changed.")).toBeVisible();
  });

  it("ends the session when the desk decides so", async () => {
    const end = vi.fn(async () => ok({ stopped: true, status: sampleStatus() }));
    show(
      talking(
        reply({
          over: true,
          decision: { action: "end_session", minutes: null, reason: "done for today" },
          applied: false,
        }),
        { end },
      ),
    );
    await say("I'm done, I want to stop");
    expect(await screen.findByText("End the session now?")).toBeVisible();
    expect(end).not.toHaveBeenCalled();
    await userEvent.click(screen.getByRole("button", { name: "End session" }));
    expect(await screen.findByText('Ended "physics worksheet" (35 min early).')).toBeVisible();
    expect(end).toHaveBeenCalledWith("done for today");
    expect(screen.queryByText("End the session now?")).toBeNull();
  });

  it("keeps the session when the user says no to ending it", async () => {
    const end = vi.fn(async () => ok({ stopped: true, status: sampleStatus() }));
    show(
      talking(
        reply({
          over: true,
          decision: { action: "end_session", minutes: null, reason: "done for today" },
          applied: false,
        }),
        { end },
      ),
    );
    await say("I'm done, I want to stop");
    await userEvent.click(await screen.findByRole("button", { name: "Keep working" }));
    expect(screen.getByText("The session goes on.")).toBeVisible();
    expect(screen.queryByRole("button", { name: "End session" })).toBeNull();
    expect(end).not.toHaveBeenCalled();
  });

  it("gives up after the last turn", async () => {
    show(talking(reply({ text: "Tell me more.", turn: 6, over: true })));
    await say("because");
    expect(await screen.findByText("No decision after 6 replies: nothing changed.")).toBeVisible();
  });

  it("asks again after an empty answer", async () => {
    show(talking(reply()));
    await say("hm");
    expect(
      await screen.findByText("Warden: (no usable answer: try saying it another way)"),
    ).toBeVisible();
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });

  it("offers the fallback pass when the model can't be reached", async () => {
    const api = talking(
      reply({
        over: true,
        failed: "Claude Code is out of usage",
        unreachable: true,
        fallback: 10,
      }),
      {
        overrideFallback: async () =>
          ok({
            decision: { action: "grant", minutes: 10, reason: "model unreachable" },
            applied: true,
            pass: { key: STEAM.key, minutes: 10, until: NOW + 600 },
            overrides_left: 1,
          }),
      },
    );
    show(api);
    await say("the physics mod page");
    expect(
      await screen.findByText("Can't reach the model (claude-code): Claude Code is out of usage."),
    ).toBeVisible();
    await userEvent.click(screen.getByRole("button", { name: "Take a 10-minute pass" }));
    expect(api.overrideFallback).toHaveBeenCalledWith("c0ffee");
    expect(
      await screen.findByText(
        `Pass: steam for 10 min, until ${clock(NOW + 600)}. 1 override left.`,
      ),
    ).toBeVisible();
    expect(screen.queryByRole("button", { name: /Take a/ })).not.toBeInTheDocument();
  });

  it("says a refused fallback pass", async () => {
    const api = talking(
      reply({ over: true, failed: "timed out", unreachable: true, fallback: 10 }),
      {
        overrideFallback: async () => failed("no fallback pass here"),
      },
    );
    show(api);
    await say("x");
    await userEvent.click(await screen.findByRole("button", { name: "Take a 10-minute pass" }));
    expect(await screen.findByText("No pass: no fallback pass here.")).toBeVisible();
  });

  it("offers no pass when the model's answer was no use and none is left", async () => {
    show(talking(reply({ over: true, failed: "the model gave an empty answer" })));
    await say("x");
    expect(
      await screen.findByText("The model gave no usable answer (the model gave an empty answer)."),
    ).toBeVisible();
    expect(screen.getByText("Nothing changed.")).toBeVisible();
    expect(screen.queryByRole("button", { name: /Take a/ })).not.toBeInTheDocument();
  });

  it("shows a failed say in one line and lets the user try again", async () => {
    show(
      talking(reply(), { overrideSay: async () => failed("still answering your last message") }),
    );
    await say("x");
    expect(await screen.findByText("Still answering your last message.")).toBeVisible();
    expect(screen.getByRole("button", { name: "Send" })).toBeEnabled();
  });

  it("closes the conversation on Close", async () => {
    const api = talking(reply());
    show(api);
    await userEvent.click(await screen.findByRole("button", { name: "Close" }));
    expect(api.overrideClose).toHaveBeenCalledWith("c0ffee");
    expect(await screen.findByText("Blocked now")).toBeVisible();
  });

  it("closes an open conversation when the user leaves the tab", async () => {
    const api = talking(reply());
    const view = show(api);
    await screen.findByText("Why do you need steam?");
    view.unmount();
    expect(api.overrideClose).toHaveBeenCalledWith("c0ffee");
    expect(api.overrideClose).toHaveBeenCalledTimes(1);
  });

  it("closes a conversation that opened after the user left", async () => {
    let opened: (r: Result<OverrideOpened>) => void = () => {};
    const api = talking(reply(), {
      overrideOpen: () => new Promise((resolve) => (opened = resolve)),
    });
    const view = show(api);
    view.unmount();
    opened(ok(OPENED));
    await vi.waitFor(() => expect(api.overrideClose).toHaveBeenCalledWith("c0ffee"));
  });
});
