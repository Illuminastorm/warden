import { render, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { updateStudy } from "../study/store";
import { TasksScreen } from "./Tasks";

describe("TasksScreen", () => {
  it("says what it's for when empty", () => {
    render(<TasksScreen arg={null} go={vi.fn()} />);
    expect(screen.getByText(/No tasks yet/)).toBeVisible();
  });

  it("adds a task, ticks it off, and sends 'Study this' to Today", async () => {
    updateStudy((d) => ({ ...d, subjects: [{ id: "chem", name: "Chemistry", ink: "pink" }] }));
    const go = vi.fn();
    render(<TasksScreen arg={null} go={go} />);
    await userEvent.type(
      screen.getByRole("textbox", { name: "New task or assignment" }),
      "Lab report",
    );
    await userEvent.selectOptions(screen.getByRole("combobox", { name: "Subject" }), "Chemistry");
    await userEvent.click(screen.getByRole("button", { name: "Add" }));

    const undated = screen.getByRole("region", { name: "No due date" });
    expect(within(undated).getByText("Chemistry")).toBeVisible();
    await userEvent.click(within(undated).getByRole("button", { name: "Study this" }));
    expect(go).toHaveBeenCalledWith("today", expect.any(String));

    await userEvent.click(within(undated).getByRole("checkbox", { name: "Lab report" }));
    expect(screen.getByText("Done (1)")).toBeInTheDocument();
  });
});
