import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { WardenApi } from "../../../shared/api";
import { ApiProvider } from "../api";
import { day } from "../format";
import {
  A,
  at,
  emptyDay,
  everyKind,
  HOLLOW,
  sampleDay,
  sampleExplanation,
} from "../history/samples";
import { failed, fakeApi, ok } from "../test/fakeApi";
import { SummaryScreen } from "./Summary";

function show(api: WardenApi, go = vi.fn()) {
  render(
    <ApiProvider api={api}>
      <SummaryScreen arg={null} go={go} />
    </ApiProvider>,
  );
  return go;
}

describe("Summary", () => {
  it("loads today at once, and the day asked for on Show", async () => {
    const api = fakeApi({ summary: async (date) => ok(emptyDay(date)) });
    show(api);
    const today = day(Date.now() / 1000);
    expect(api.summary).toHaveBeenCalledWith(today);
    await screen.findByText(/^No sessions on /);

    const date = screen.getByLabelText("Date");
    await userEvent.clear(date);
    await userEvent.type(date, "2026-12-03");
    await userEvent.click(screen.getByRole("button", { name: "Show" }));
    expect(api.summary).toHaveBeenLastCalledWith("2026-12-03");
    expect(await screen.findByText("No sessions on Thu 3 Dec 2026.")).toBeInTheDocument();
  });

  it("shows a day with sessions, then the day's totals", async () => {
    show(fakeApi({ summary: async () => ok(sampleDay()) }));
    expect(
      await screen.findByText("Warden summary for Thu 3 Dec 2026: 2 sessions."),
    ).toBeInTheDocument();

    const first = screen.getByRole("heading", {
      name: '"statistics homework" (3c9e5a10), 09:30 to 10:12',
    }).parentElement!;
    const row = (name: string) => within(first).getByRole("rowheader", { name }).nextSibling;
    expect(row("Length")).toHaveTextContent(
      'planned 45 min, took 42 min. Ended 3 min early. Reason: "finished the problem set"',
    );
    expect(row("Time")).toHaveTextContent(
      "on task 31 min (74%), off task 9 min (21%), unknown 2 min (5%).",
    );
    expect(row("Time")).toHaveTextContent("Of the time off task, 4 min was on an override pass.");
    expect(row("Actions")).toHaveTextContent("3 nudges, 1 warning (all dry run).");
    expect(row("Overrides")).toHaveTextContent(
      "2 asked, 1 granted (5 min), 1 denied; 1 of 3 used.",
    );
    expect(row("Agent")).toHaveTextContent(
      "9 wakes, 1 failed (timed out after 30 s), median 3.8 s.",
    );
    expect(within(first).getByRole("row", { name: /Hollow Peak 5 min 2/ })).toBeInTheDocument();
    expect(
      within(first).getByRole("row", {
        name: /09:51:12 granted videos.example.com for 5 min "a lecture on regression for question 4"/,
      }),
    ).toBeInTheDocument();
    expect(
      within(first).getByRole("row", {
        name: /10:02:40 denied Hollow Peak "a game does not help with the homework"/,
      }),
    ).toBeInTheDocument();

    const second = screen.getByRole("heading", {
      name: '"read chapter 4" (8d1f2a3b), 14:00 to 14:30',
    }).parentElement!;
    expect(second).toHaveTextContent("No focus adapter: time is counted by what was running.");
    expect(second).toHaveTextContent("2 nudges (1 in dry run).");
    expect(second).toHaveTextContent("none asked; 0 of 3 used.");

    const total = screen.getByRole("heading", { name: "Total: 2 sessions" }).parentElement!;
    expect(total).toHaveTextContent("planned 1 h 15 min, took 1 h 12 min.");
    expect(total).toHaveTextContent("5 nudges, 1 warning (5 in dry run).");
    expect(within(total).getAllByRole("button", { name: "Explain" })).toHaveLength(3);
    expect(
      screen.getByText(
        "Unknown is time Warden can't count: nothing judged yet, unsure, or not watching.",
      ),
    ).toBeInTheDocument();
  });

  it("an empty day says so", async () => {
    show(fakeApi({ summary: async () => ok(emptyDay("2026-12-04")) }));
    expect(await screen.findByText("No sessions on Fri 4 Dec 2026.")).toBeInTheDocument();
    expect(screen.queryByRole("table")).not.toBeInTheDocument();
  });

  it("an override's Explain goes to Explain at its time", async () => {
    const go = show(fakeApi({ summary: async () => ok(sampleDay()) }));
    const row = await screen.findByRole("row", { name: /10:02:40 denied Hollow Peak/ });
    await userEvent.click(within(row).getByRole("button", { name: "Explain" }));
    expect(go).toHaveBeenCalledWith("explain", "2026-12-03 10:02:40");
  });

  it("a distraction's Explain goes to when it was first judged off task", async () => {
    const verdict = everyKind().find((e) => e.kind === "verdict")!;
    const offAt = at(9, 58, 5);
    const explain = vi.fn(async () =>
      ok(
        sampleExplanation({
          entries: [
            { ...verdict, key: HOLLOW, verdict: "on", ts: at(9, 40) },
            { ...verdict, key: HOLLOW, verdict: "off", ts: offAt, session_id: A },
          ],
        }),
      ),
    );
    const go = show(fakeApi({ summary: async () => ok(sampleDay()), explain }));
    const row = await screen.findAllByRole("row", { name: /Hollow Peak 5 min 2/ });
    await userEvent.click(within(row[0]!).getByRole("button", { name: "Explain" }));
    // the session (09:30 to 10:12) fits in one hour-wide window either side of 10:30
    expect(explain).toHaveBeenCalledWith("2026-12-03", "10:30:00", 3600);
    expect(go).toHaveBeenCalledWith("explain", "2026-12-03 09:58:05");
  });

  it("a distraction with no verdict found goes to its session's start", async () => {
    const go = show(
      fakeApi({
        summary: async () => ok(sampleDay()),
        explain: async () => ok(sampleExplanation({ entries: [] })),
      }),
    );
    const [row] = await screen.findAllByRole("row", { name: /telegram-desktop 3 min 1/ });
    await userEvent.click(within(row!).getByRole("button", { name: "Explain" }));
    expect(go).toHaveBeenCalledWith("explain", "2026-12-03 14:00:00");
  });

  it("a failed call shows its error in one line", async () => {
    show(
      fakeApi({
        summary: async () => failed("No sessions logged yet: start one with `warden start`."),
      }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "No sessions logged yet: start one with `warden start`.",
    );
  });

  it("a failed lookup for a distraction stays on Summary", async () => {
    const go = show(
      fakeApi({
        summary: async () => ok(sampleDay()),
        explain: async () => failed("warden: can't read the history"),
      }),
    );
    const [row] = await screen.findAllByRole("row", { name: /Hollow Peak 5 min 2/ });
    await userEvent.click(within(row!).getByRole("button", { name: "Explain" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("warden: can't read the history");
    expect(go).not.toHaveBeenCalled();
    expect(screen.getByText("Warden summary for Thu 3 Dec 2026: 2 sessions.")).toBeInTheDocument();
  });
});
