import { act, render, screen } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type { Result } from "../../shared/api";
import { usePolled } from "./hooks";

function Show({ fetch }: { fetch: () => Promise<Result<number>> }) {
  const { result } = usePolled(fetch, 1000);
  if (result === null) return <p>waiting</p>;
  return <p>{result.ok ? `value ${result.value}` : `error ${result.error}`}</p>;
}

describe("usePolled", () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it("asks at once, then on every interval", async () => {
    let n = 0;
    const fetch = vi.fn(async (): Promise<Result<number>> => ({ ok: true, value: ++n }));
    render(<Show fetch={fetch} />);
    await act(async () => {});
    expect(screen.getByText("value 1")).toBeInTheDocument();
    await act(async () => vi.advanceTimersByTime(1000));
    expect(screen.getByText("value 2")).toBeInTheDocument();
  });

  it("never asks twice at once", async () => {
    let release: (r: Result<number>) => void = () => {};
    const fetch = vi.fn(() => new Promise<Result<number>>((resolve) => (release = resolve)));
    render(<Show fetch={fetch} />);
    await act(async () => vi.advanceTimersByTime(3000));
    expect(fetch).toHaveBeenCalledTimes(1);
    await act(async () => release({ ok: true, value: 7 }));
    expect(screen.getByText("value 7")).toBeInTheDocument();
  });

  it("turns a rejected call into an error result", async () => {
    render(<Show fetch={() => Promise.reject(new Error("boom"))} />);
    await act(async () => {});
    expect(screen.getByText("error Error: boom")).toBeInTheDocument();
  });
});
