/**
 * A stand-in for `window.warden` in screen tests, and sample replies to build on.
 * Every method the test doesn't give answers "not stubbed".
 */
import { vi } from "vitest";
import {
  METHODS,
  type Result,
  type SessionStatus,
  type Status,
  type WardenApi,
} from "../../../shared/api";

export function ok<T>(value: T): Result<T> {
  return { ok: true, value };
}

export function failed(error: string, notRunning = false): Result<never> {
  return { ok: false, error, notRunning };
}

/** A WardenApi whose every method is a vi.fn(); `given` sets some of them. */
export function fakeApi(given: Partial<WardenApi> = {}): WardenApi {
  const api = {} as Record<string, unknown>;
  for (const method of METHODS) {
    api[method] = vi.fn(given[method] ?? (async () => failed("not stubbed")));
  }
  return api as unknown as WardenApi;
}

export const NOW = 1_796_400_000; // 2026-12-04, around noon UTC

export function sampleSession(over: Partial<SessionStatus> = {}): SessionStatus {
  return {
    id: "3f2a9c1e",
    task: "physics worksheet",
    minutes: 45,
    started_at: NOW - 600,
    ends_at: NOW + 2100,
    remaining_s: 2100,
    focus_adapter: "hyprland",
    apps: 5,
    focused: { app_id: "app-foot-1234.scope", name: "foot", title: "~/physics" },
    triggers: 3,
    offtask: [],
    frozen: [],
    strikes: {},
    overrides_used: 0,
    overrides_max: 3,
    overrides_left: 3,
    sensed_at: NOW - 1,
    watching_since: NOW - 600,
    names: { "app-foot-1234.scope": "foot" },
    blocked: [],
    passes: [],
    ...over,
  };
}

export function sampleStatus(over: Partial<Status> = {}): Status {
  return {
    pid: 4242,
    now: NOW,
    dry_run: true,
    tick_s: 2,
    focus_adapter: "hyprland",
    browser: { listening: true, connected: 1 },
    model: {
      state: "ok",
      since: NOW - 300,
      backend: "claude-code",
      fallback: "ollama",
      cause: null,
      reason: null,
      last_failure: null,
    },
    session: null,
    ...over,
  };
}
