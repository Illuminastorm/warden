import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it } from "vitest";
import { App } from "./App";
import { ApiProvider } from "./api";
import { fakeApi } from "./test/fakeApi";

describe("App", () => {
  it("shows Today first and switches tabs", async () => {
    window.location.hash = "";
    render(
      <ApiProvider api={fakeApi()}>
        <App />
      </ApiProvider>,
    );
    expect(screen.getByRole("button", { name: "Today" })).toHaveAttribute("aria-current", "page");
    await userEvent.click(screen.getByRole("button", { name: "Labels" }));
    expect(screen.getByRole("button", { name: "Labels" })).toHaveAttribute("aria-current", "page");
    expect(window.location.hash).toBe("#labels");
  });

  it("opens the tab named in the address", () => {
    window.location.hash = "#summary";
    render(
      <ApiProvider api={fakeApi()}>
        <App />
      </ApiProvider>,
    );
    expect(screen.getByRole("button", { name: "Sessions" })).toHaveAttribute(
      "aria-current",
      "page",
    );
  });
});
