import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { CompiledProfile, Result, WardenApi } from "../../../shared/api";
import { ApiProvider } from "../api";
import { failed, fakeApi, ok, sampleSession, sampleStatus } from "../test/fakeApi";
import { StartScreen } from "./Start";

const COMPILED: CompiledProfile = {
  profile: {
    task: "physics worksheet",
    minutes: 30,
    allowed_apps: ["code", "zathura"],
    allowed_domains: ["wikipedia.org"],
    keywords: ["momentum"],
    forbidden: ["steam"],
  },
  compiled: true,
  error: null,
};

function show(api: WardenApi, go = vi.fn()) {
  render(
    <ApiProvider api={api}>
      <StartScreen arg={null} go={go} />
    </ApiProvider>,
  );
  return go;
}

async function fill(task: string, minutes: string) {
  await userEvent.type(screen.getByRole("textbox", { name: "Task" }), task);
  const box = screen.getByRole("spinbutton", { name: "Minutes" });
  await userEvent.clear(box);
  await userEvent.type(box, minutes);
}

describe("StartScreen", () => {
  it("starts with 45 minutes and the profile box ticked", () => {
    show(fakeApi());
    expect(screen.getByRole("spinbutton", { name: "Minutes" })).toHaveValue(45);
    expect(
      screen.getByRole("checkbox", { name: "Ask the model for a task profile" }),
    ).toBeChecked();
  });

  it("refuses while a session is running, and asks no model", async () => {
    const api = fakeApi({ status: async () => ok(sampleStatus({ session: sampleSession() })) });
    show(api);
    await fill("essay", "30");
    await userEvent.click(screen.getByRole("button", { name: "Ask the model" }));
    expect(
      await screen.findByText(
        'A session is already running ("physics worksheet"): end it on the Status tab first.',
      ),
    ).toBeVisible();
    expect(api.compileProfile).not.toHaveBeenCalled();
    expect(api.start).not.toHaveBeenCalled();
  });

  it("says Warden isn't running, and asks no model", async () => {
    const api = fakeApi({ status: async () => failed("no daemon", true) });
    show(api);
    await fill("essay", "30");
    await userEvent.click(screen.getByRole("button", { name: "Ask the model" }));
    expect(await screen.findByText("Warden isn't running.")).toBeVisible();
    expect(api.compileProfile).not.toHaveBeenCalled();
  });

  it("compiles, lets the lists be edited, and starts with the kept entries", async () => {
    let answer: (r: Result<CompiledProfile>) => void = () => {};
    const api = fakeApi({
      status: async () => ok(sampleStatus()),
      compileProfile: () => new Promise((resolve) => (answer = resolve)),
      start: async () => ok(sampleStatus({ session: sampleSession() })),
    });
    const go = show(api);
    await fill("physics worksheet", "30");
    await userEvent.keyboard("{Enter}");
    expect(await screen.findByText("Asking the model…")).toBeVisible();
    expect(screen.getByRole("button", { name: "Ask the model" })).toBeDisabled();
    expect(api.compileProfile).toHaveBeenCalledWith("physics worksheet", 30);

    answer(ok(COMPILED));
    const profile = await screen.findByRole("region", { name: "Task profile" });
    expect(screen.queryByText("Asking the model…")).not.toBeInTheDocument();
    expect(
      within(profile).getByText('Task profile for "physics worksheet" (30 min)'),
    ).toBeVisible();
    await userEvent.click(within(profile).getByRole("checkbox", { name: "zathura" }));
    await userEvent.type(
      within(profile).getByRole("textbox", { name: "Add to allowed sites" }),
      "khanacademy.org{Enter}",
    );
    await userEvent.type(
      within(profile).getByRole("textbox", { name: "Add to forbidden" }),
      "discord{Enter}",
    );
    expect(within(profile).getByRole("checkbox", { name: "khanacademy.org" })).toBeChecked();

    await userEvent.click(within(profile).getByRole("button", { name: "Start" }));
    expect(api.start).toHaveBeenCalledWith("physics worksheet", 30, {
      allowed_apps: ["code"],
      allowed_domains: ["wikipedia.org", "khanacademy.org"],
      keywords: ["momentum"],
      forbidden: ["steam", "discord"],
    });
    expect(go).toHaveBeenCalledWith("status");
  });

  it("with the profile box off, starts with no profile", async () => {
    const api = fakeApi({
      status: async () => ok(sampleStatus()),
      start: async () => ok(sampleStatus({ session: sampleSession() })),
    });
    const go = show(api);
    await fill("reading", "20");
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Ask the model for a task profile" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(api.compileProfile).not.toHaveBeenCalled();
    expect(api.start).toHaveBeenCalledWith("reading", 20, null);
    expect(go).toHaveBeenCalledWith("status");
  });

  it("shows a failed compile, and starts with an empty profile", async () => {
    const empty: CompiledProfile = {
      profile: {
        task: "physics worksheet",
        minutes: 45,
        allowed_apps: [],
        allowed_domains: [],
        keywords: [],
        forbidden: [],
      },
      compiled: false,
      error: "Claude Code timed out",
    };
    const api = fakeApi({
      status: async () => ok(sampleStatus()),
      compileProfile: async () => ok(empty),
      start: async () => ok(sampleStatus({ session: sampleSession() })),
    });
    show(api);
    await userEvent.type(screen.getByRole("textbox", { name: "Task" }), "physics worksheet{Enter}");
    expect(
      await screen.findByText("Couldn't compile a task profile: Claude Code timed out"),
    ).toBeVisible();
    expect(
      screen.getByText("The profile is empty: the agent will judge each app as it comes up."),
    ).toBeVisible();
    expect(screen.getAllByText("None")).toHaveLength(4);
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(api.start).toHaveBeenCalledWith("physics worksheet", 45, {
      allowed_apps: [],
      allowed_domains: [],
      keywords: [],
      forbidden: [],
    });
  });

  it("shows a failed start in one line and stays", async () => {
    const api = fakeApi({
      status: async () => ok(sampleStatus()),
      start: async () => failed("a session is already running"),
    });
    const go = show(api);
    await fill("reading", "20");
    await userEvent.click(
      screen.getByRole("checkbox", { name: "Ask the model for a task profile" }),
    );
    await userEvent.click(screen.getByRole("button", { name: "Start" }));
    expect(await screen.findByText("A session is already running.")).toBeVisible();
    expect(go).not.toHaveBeenCalled();
  });

  it("checks the minutes before asking Warden anything", async () => {
    const api = fakeApi();
    show(api);
    const box = screen.getByRole("spinbutton", { name: "Minutes" });
    await userEvent.clear(box);
    await userEvent.type(box, "0");
    await userEvent.type(screen.getByRole("textbox", { name: "Task" }), "x");
    await userEvent.click(screen.getByRole("button", { name: "Ask the model" }));
    expect(box).toBeInvalid(); // the browser says why, and the form isn't sent
    expect(api.status).not.toHaveBeenCalled();
  });
});
