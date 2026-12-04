import { render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import type { Candidate, Label, Result, WardenApi } from "../../../shared/api";
import { ApiProvider } from "../api";
import { sampleCandidates } from "../history/samples";
import { failed, fakeApi, ok } from "../test/fakeApi";
import { LabelsScreen } from "./Labels";

/** A fake whose label() and acceptLabels() act on a candidates list, as warden-eval does. */
function labelling(cases: Candidate[] = sampleCandidates(), over: Partial<WardenApi> = {}) {
  let have = cases;
  return fakeApi({
    candidates: async () => ok(have),
    label: async (id: string, label: Label | null): Promise<Result<null>> => {
      if (!have.some((c) => c.id === id)) return failed(`warden-eval: no candidate ${id}`);
      have = have.map((c) => (c.id === id ? { ...c, label } : c));
      return ok(null);
    },
    acceptLabels: async () => {
      const moved = have.filter((c) => c.label !== null).length;
      have = have.filter((c) => c.label === null);
      return ok({ moved, left: have.length });
    },
    ...over,
  });
}

function show(api: WardenApi) {
  render(
    <ApiProvider api={api}>
      <LabelsScreen arg={null} go={vi.fn()} />
    </ApiProvider>,
  );
}

const group = (id: string) => screen.getByRole("radiogroup", { name: `Label of ${id}` });
const radio = (id: string, name: string) => within(group(id)).getByRole("radio", { name });
const VIDEOS = "videos-example-com-5e6f7a8b";
const HOLLOW = "hollow-peak-1a2b3c4d";
const ZATHURA = "zathura-9c0d1e2f";

describe("Labels", () => {
  it("lists every case with its task, facts, trigger, source and note", async () => {
    show(labelling());
    expect(await screen.findByText("1 labelled, 2 left.")).toBeInTheDocument();
    const rows = screen.getAllByRole("row").filter((r) => r.closest("tbody"));
    expect(rows).toHaveLength(3);
    expect(rows[0]).toHaveTextContent("statistics homework");
    expect(rows[0]).toHaveTextContent('window "Hollow Peak"');
    expect(rows[0]).toHaveTextContent(
      "CPU 91.2%, GPU 78.5%, 2310 MB, running 7 min, focused, looks like a game, game markers: proton",
    );
    expect(rows[0]).toHaveTextContent("new app");
    expect(rows[0]).toHaveTextContent("db:3c9e5a10");
    expect(within(rows[0]!).getByText("Profile")).toBeInTheDocument();
    expect(rows[0]).toHaveTextContent("Allowed apps: zathura");
    expect(rows[1]).toHaveTextContent("videos.example.com/watch");
    expect(rows[1]).toHaveTextContent('tab "Regression in ten minutes"');
    expect(rows[1]).toHaveTextContent("tab change");
    expect(rows[1]).toHaveTextContent("Note: a lecture, or not");
    expect(rows[2]).toHaveTextContent("read chapter 4, 30 min");
    expect(rows[2]).toHaveTextContent("session start");
    expect(radio(HOLLOW, "Off")).toBeChecked();
    expect(radio(VIDEOS, "Not labelled")).toBeChecked();
  });

  it("labels by click, and clears", async () => {
    const api = labelling();
    show(api);
    await screen.findByText("1 labelled, 2 left.");
    await userEvent.click(radio(VIDEOS, "On"));
    expect(api.label).toHaveBeenCalledWith(VIDEOS, "on");
    expect(radio(VIDEOS, "On")).toBeChecked();
    expect(await screen.findByText("2 labelled, 1 left.")).toBeInTheDocument();

    await userEvent.click(radio(HOLLOW, "Not labelled"));
    expect(api.label).toHaveBeenLastCalledWith(HOLLOW, null);
    expect(await screen.findByText("1 labelled, 2 left.")).toBeInTheDocument();
    expect(radio(HOLLOW, "Not labelled")).toBeChecked();
  });

  it("moves with j/k and the arrows, and labels with o, f and u", async () => {
    const api = labelling();
    show(api);
    await screen.findByText("1 labelled, 2 left.");

    await userEvent.keyboard("o"); // nothing selected yet: nothing happens
    expect(api.label).not.toHaveBeenCalled();

    await userEvent.keyboard("j");
    expect(radio(HOLLOW, "Off")).toHaveFocus();
    await userEvent.keyboard("j");
    expect(radio(VIDEOS, "Not labelled")).toHaveFocus();
    await userEvent.keyboard("o");
    expect(api.label).toHaveBeenLastCalledWith(VIDEOS, "on");
    expect(radio(VIDEOS, "On")).toBeChecked();
    expect(radio(VIDEOS, "On")).toHaveFocus();

    await userEvent.keyboard("{ArrowDown}");
    expect(radio(ZATHURA, "Not labelled")).toHaveFocus();
    await userEvent.keyboard("f");
    expect(api.label).toHaveBeenLastCalledWith(ZATHURA, "off");
    await userEvent.keyboard("j"); // the last case stays selected
    expect(radio(ZATHURA, "Off")).toHaveFocus();

    await userEvent.keyboard("{ArrowUp}k");
    expect(radio(HOLLOW, "Off")).toHaveFocus();
    await userEvent.keyboard("u");
    expect(api.label).toHaveBeenLastCalledWith(HOLLOW, null);
    expect(await screen.findByText("2 labelled, 1 left.")).toBeInTheDocument();
  });

  it("runs one label at a time, in order", async () => {
    const order: string[] = [];
    let release = () => {};
    const api = labelling(sampleCandidates(), {
      label: async (id, label) => {
        order.push(`start ${id} ${label}`);
        if (order.length === 1) await new Promise<void>((r) => (release = r));
        order.push(`end ${id} ${label}`);
        return ok(null);
      },
    });
    show(api);
    await screen.findByText("1 labelled, 2 left.");
    await userEvent.click(radio(VIDEOS, "On"));
    await userEvent.click(radio(ZATHURA, "Off"));
    expect(order).toEqual([`start ${VIDEOS} on`]);
    expect(screen.getByText("3 labelled, 0 left.")).toBeInTheDocument(); // shown at once
    release();
    await waitFor(() =>
      expect(order).toEqual([
        `start ${VIDEOS} on`,
        `end ${VIDEOS} on`,
        `start ${ZATHURA} off`,
        `end ${ZATHURA} off`,
      ]),
    );
  });

  it("moves the labelled cases to judge.jsonl and says how many", async () => {
    const api = labelling();
    show(api);
    await screen.findByText("1 labelled, 2 left.");
    await userEvent.click(radio(VIDEOS, "Off"));
    await userEvent.click(
      screen.getByRole("button", { name: "Move labelled cases to judge.jsonl" }),
    );
    expect(await screen.findByRole("status")).toHaveTextContent(
      "Moved 2 labelled cases into judge.jsonl; 1 still to label.",
    );
    expect(api.acceptLabels).toHaveBeenCalledTimes(1);
    expect(await screen.findByText("0 labelled, 1 left.")).toBeInTheDocument();
    expect(
      screen.queryByRole("radiogroup", { name: `Label of ${HOLLOW}` }),
    ).not.toBeInTheDocument();
  });

  it("a failed label shows its error and changes nothing", async () => {
    const api = labelling(sampleCandidates(), {
      label: async () => failed("warden-eval: no candidate videos-example-com-5e6f7a8b"),
    });
    show(api);
    await screen.findByText("1 labelled, 2 left.");
    await userEvent.click(radio(VIDEOS, "On"));
    expect(await screen.findByRole("alert")).toHaveTextContent(
      "warden-eval: no candidate videos-example-com-5e6f7a8b",
    );
    expect(radio(VIDEOS, "Not labelled")).toBeChecked();
    expect(screen.getByText("1 labelled, 2 left.")).toBeInTheDocument();
  });

  it("a failed accept shows its error and keeps the cases", async () => {
    show(
      labelling(sampleCandidates(), { acceptLabels: async () => failed("warden-eval: bad line") }),
    );
    await screen.findByText("1 labelled, 2 left.");
    await userEvent.click(
      screen.getByRole("button", { name: "Move labelled cases to judge.jsonl" }),
    );
    expect(await screen.findByRole("alert")).toHaveTextContent("warden-eval: bad line");
    expect(radio(HOLLOW, "Off")).toBeChecked();
  });

  it("says when there is nothing to label, or the list can't be read", async () => {
    show(labelling([]));
    expect(
      await screen.findByText(
        "No cases to label. Run warden-eval candidates to make them from your sessions.",
      ),
    ).toBeInTheDocument();
  });

  it("shows a failed list in one line", async () => {
    show(fakeApi({ candidates: async () => failed("can't read evals/candidates.jsonl") }));
    expect(await screen.findByRole("alert")).toHaveTextContent("can't read evals/candidates.jsonl");
  });
});
