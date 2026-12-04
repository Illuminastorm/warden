import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { WardenApi } from "../../../shared/api";
import { ApiProvider } from "../api";
import { at, everyKind, sampleExplanation } from "../history/samples";
import { failed, fakeApi, ok } from "../test/fakeApi";
import { ExplainScreen } from "./Explain";

function show(api: WardenApi, arg: string | null = null) {
  render(
    <ApiProvider api={api}>
      <ExplainScreen arg={arg} go={vi.fn()} />
    </ApiProvider>,
  );
}

describe("Explain", () => {
  it("fills the form from its arg and loads at once", async () => {
    const api = fakeApi({ explain: async () => ok(sampleExplanation()) });
    show(api, "2026-12-03 10:04:31");
    expect(api.explain).toHaveBeenCalledWith("2026-12-03", "10:04:31", 60);
    expect(screen.getByLabelText("Date")).toHaveValue("2026-12-03");
    expect(screen.getByLabelText("Time")).toHaveValue("10:04:31");
    expect(screen.getByLabelText("Window (seconds)")).toHaveValue(60);
    expect(
      await screen.findByText("Around 10:04:31 on Thu 3 Dec 2026 (10:03:31 to 10:05:31)."),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'Session: "statistics homework" (3c9e5a10), from 09:30 to 10:12, ended 3 min early.',
      ),
    ).toBeInTheDocument();
    expect(
      screen.getByText(
        'In focus: Hollow Peak, window "Hollow Peak". Judged off task by the agent at 09:58:05: ' +
          '"a game; the task is statistics homework"',
      ),
    ).toBeInTheDocument();
  });

  it("asks again with the form's date, time and window", async () => {
    const api = fakeApi({ explain: async () => ok(sampleExplanation()) });
    show(api, "2026-12-03 10:04:31");
    await screen.findByText(/^Around /);
    const windowS = screen.getByLabelText("Window (seconds)");
    await userEvent.clear(windowS);
    await userEvent.type(windowS, "300{Enter}");
    expect(api.explain).toHaveBeenLastCalledWith("2026-12-03", "10:04:31", 300);

    await userEvent.clear(windowS);
    await userEvent.type(windowS, "4000{Enter}"); // over 3600: not asked
    expect(api.explain).toHaveBeenCalledTimes(2);

    await userEvent.clear(windowS);
    await userEvent.type(windowS, "60");
    await userEvent.clear(screen.getByLabelText("Date"));
    await userEvent.click(screen.getByRole("button", { name: "Explain" }));
    expect(screen.getByRole("alert")).toHaveTextContent("Give a date as YYYY-MM-DD.");
    expect(api.explain).toHaveBeenCalledTimes(2);
  });

  it("without an arg, explains now", () => {
    const api = fakeApi({ explain: async () => ok(sampleExplanation()) });
    show(api);
    const [date, time, windowS] = vi.mocked(api.explain).mock.calls[0]!;
    expect(date).toMatch(/^\d{4}-\d{2}-\d{2}$/);
    expect(time).toMatch(/^\d{2}:\d{2}:\d{2}$/);
    expect(windowS).toBe(60);
  });

  it("shows each kind of entry as a row: time, kind, app, what happened", async () => {
    show(fakeApi({ explain: async () => ok(sampleExplanation()) }), "2026-12-03 10:04:31");
    const table = (await screen.findByRole("columnheader", { name: "What happened" })).closest(
      "table",
    )!;
    const rows = within(table).getAllByRole("row").slice(1);
    // a wake's tool calls are rows of their own table, inside their trigger's row
    const entries = rows.filter((r) => r.closest("table") === table);
    expect(entries).toHaveLength(everyKind().length);
    const cells = (i: number) =>
      Array.from(entries[i]!.children).map((c) => c.firstChild?.textContent ?? "");
    expect(cells(0)).toEqual([
      "10:03:33",
      "Session",
      "",
      'Session started: "statistics homework" for 45 min (3c9e5a10).',
    ]);
    expect(cells(4)).toEqual(["10:03:50", "Trigger", "Hollow Peak", "Hollow Peak got busy (gpu)."]);
    expect(cells(7)).toEqual([
      "10:04:31",
      "Verdict",
      "Pixel Racer",
      'Verdict: Pixel Racer is off task, by the agent: "a game; the task is statistics homework"',
    ]);
    expect(entries[8]).toHaveTextContent(
      'Nudged Pixel Racer: "Back to the homework." (dry run: nothing was done).',
    );
    expect(entries[9]).toHaveTextContent("Froze Hollow Peak (not done: the app is protected).");
    expect(entries[12]).toHaveTextContent(
      'Override granted: videos.example.com for 5 min. Reason: "a lecture for question 4"',
    );
    expect(entries[13]).toHaveTextContent(
      'Override denied for Hollow Peak. Reason: "a game does not help"',
    );
    expect(entries[14]).toHaveTextContent(
      'Session ended 3 min early (3c9e5a10). Reason: "finished the problem set"',
    );
  });

  it("puts each wake in a <details> with its tool calls, latency and error", async () => {
    show(fakeApi({ explain: async () => ok(sampleExplanation()) }), "2026-12-03 10:04:31");
    const ok_ = await screen.findByText(
      "The agent woke (prompt warden-v2, 3.8 s) and made 3 tool calls.",
    );
    const details = ok_.closest("details")!;
    expect(details).not.toHaveAttribute("open");
    await userEvent.click(ok_);
    expect(details).toHaveAttribute("open");
    const calls = within(details).getAllByRole("row").slice(1);
    expect(calls[0]).toHaveTextContent(
      '1inspect_appapp_id="app-pixel-racer-5120.scope"{"name": "Pixel Racer", "cpu_pct": 64.8}',
    );
    expect(calls[1]).toHaveTextContent(
      'remember_verdictapp_id="app-pixel-racer-5120.scope", verdict="off", reason="a game"recorded: off',
    );
    expect(details).toHaveTextContent(
      'It worded the nudge for Pixel Racer: "Back to the homework."',
    );

    const stopped = screen
      .getByText(
        "The agent woke (prompt warden-v2, 30.0 s) and made 1 tool call. It stopped early.",
      )
      .closest("details")!;
    expect(stopped).toHaveTextContent(
      "It stopped early: timed out after 30 s. Nothing it decided was used.",
    );
  });

  it("shows why each verdict, and the ladders", async () => {
    show(fakeApi({ explain: async () => ok(sampleExplanation()) }), "2026-12-03 10:04:31");
    const origins = (await screen.findByRole("heading", { name: "Judged before this" }))
      .nextElementSibling as HTMLElement;
    expect(within(origins).getAllByRole("row")[1]).toHaveTextContent(
      'Hollow Peakoff taskby the agent09:58:05"a game; the task is statistics homework"',
    );
    const ladders = screen.getByRole("heading", { name: "Ladder so far" })
      .nextElementSibling as HTMLElement;
    expect(within(ladders).getAllByRole("row")[1]).toHaveTextContent(
      "Hollow Peaknudge 09:58:25, warning 10:03:40 (all dry run)",
    );
  });

  it("with nothing in the window, names what came just before and after", async () => {
    const before = everyKind().at(-1)!;
    show(
      fakeApi({
        explain: async () =>
          ok(
            sampleExplanation({
              at: at(11, 0),
              since: at(10, 59),
              until: at(11, 1),
              session: null,
              focus: null,
              entries: [],
              origins: [],
              ladders: [],
              before,
              after: null,
            }),
          ),
      }),
      "2026-12-03 11:00:00",
    );
    expect(await screen.findByText("No session was running then.")).toBeInTheDocument();
    expect(screen.getByText("Nothing happened between 10:59:00 and 11:01:00.")).toBeInTheDocument();
    expect(
      screen.getByText(/^Before that, Thu 3 Dec 2026 10:05:30: Session ended 3 min early/),
    ).toBeInTheDocument();
    expect(screen.getByText("After that: nothing.")).toBeInTheDocument();
    expect(screen.queryByRole("heading")).not.toBeInTheDocument();
  });

  it("a failed call shows its error in one line", async () => {
    show(
      fakeApi({
        explain: async () => failed("No sessions logged yet: start one with `warden start`."),
      }),
      "2026-12-03 10:04:31",
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No sessions logged yet: start one with `warden start`.",
    );
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("a bad arg says so and asks nothing", () => {
    const api = fakeApi();
    show(api, "yesterday");
    expect(screen.getByRole("alert")).toHaveTextContent(
      'Not a time: "yesterday" (try 2026-12-03 10:42:05).',
    );
    expect(api.explain).not.toHaveBeenCalled();
  });
});
