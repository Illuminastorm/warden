/**
 * Breaks in a running session (`warden pause` / `warden resume`). The daemon holds the rule,
 * one break of `pause_minutes` per 30 min of the session, and refuses past it; the window
 * shows what is left and greys the button out when nothing is.
 */
import { useState } from "react";
import type { PauseRule, SessionStatus } from "../../../shared/api";
import { useApi } from "../api";
import { clock } from "../format";
import { errorText } from "./words";

export const DEFAULT_RULE: PauseRule = { minutes: 5, every_minutes: 30 };

function plural(n: number, word: string): string {
  return `${n} ${word}${n === 1 ? "" : "s"}`;
}

/** How many breaks a session of `minutes` gets. */
export function breaksFor(minutes: number, rule: PauseRule = DEFAULT_RULE): number {
  return Math.max(0, Math.floor(minutes / rule.every_minutes));
}

/** For the start screen: what the planned length earns. */
export function breaksHint(minutes: number, rule: PauseRule = DEFAULT_RULE): string {
  const n = breaksFor(minutes, rule);
  const every = `one per ${rule.every_minutes} min of study`;
  if (n === 0) return `No breaks in a session this short (${every}).`;
  return `You get ${plural(n, "break")} of ${rule.minutes} min (${every}).`;
}

export function pausedLine(session: SessionStatus): string | null {
  if (session.paused_until == null) return null;
  return `On a break until ${clock(session.paused_until)}: Warden watches nothing. The session now ends at ${clock(session.ends_at)}.`;
}

/** "1 of 2 breaks left", or null from an older daemon that doesn't count them. */
export function breaksLeftLine(session: SessionStatus): string | null {
  if (session.pauses_max == null) return null;
  if (session.pauses_max === 0) return "No breaks in this session";
  const left = Math.max(0, session.pauses_max - (session.pauses_used ?? 0));
  return `${left} of ${plural(session.pauses_max, "break")} left`;
}

export function PauseControls({
  session,
  onNote,
  onDone,
}: {
  session: SessionStatus;
  onNote: (note: string) => void;
  onDone: () => void;
}) {
  const api = useApi();
  const [busy, setBusy] = useState(false);
  const minutes = session.pause_minutes ?? DEFAULT_RULE.minutes;
  const left = session.pauses_max == null ? null : session.pauses_max - (session.pauses_used ?? 0);

  const pause = async () => {
    if (busy) return;
    setBusy(true);
    const reply = await api.pause();
    setBusy(false);
    onNote(reply.ok ? `On a ${minutes}-min break.` : errorText(reply));
    onDone();
  };

  const resume = async () => {
    if (busy) return;
    setBusy(true);
    const reply = await api.resume();
    setBusy(false);
    if (!reply.ok) onNote(errorText(reply));
    else onNote(reply.value.resumed ? "Back on." : "Nothing is paused.");
    onDone();
  };

  if (session.paused_until != null) {
    return (
      <button type="button" className="primary" disabled={busy} onClick={() => void resume()}>
        I'm back
      </button>
    );
  }
  const none = left !== null && left <= 0;
  return (
    <button
      type="button"
      disabled={busy || none}
      title={none ? "No breaks left in this session" : undefined}
      onClick={() => void pause()}
    >
      Take a {minutes}-min break
    </button>
  );
}
