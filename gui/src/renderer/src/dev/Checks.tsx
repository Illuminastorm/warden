import type { Entry, Explanation, Result, SessionStatus } from "../../../shared/api";
import { useApi } from "../api";
import { clockSeconds, day } from "../format";
import { usePolled } from "../hooks";
import { EntryTable } from "../history/Entries";
import { errorText } from "../session/words";

/** The longest look back `warden explain` allows the window (`MAX_WINDOW_S` in main/ipc.ts). */
const MAX_WINDOW_S = 3600;
const EVERY_MS = 3000;

/** What the feed lists: each check (a trigger, with the model's wake when there was one),
 * each verdict and each action. Focus moves and the session's start and end are left out. */
export function isCheck(entry: Entry): boolean {
  if (entry.kind === "verdict" || entry.kind === "action") return true;
  return entry.kind === "trigger" && entry.trigger !== "focus_change";
}

/** The running session's checks, verdicts and actions, newest first, refreshed every few
 * seconds. Read-only (it is `warden explain`, which needs no dev token), so it shows during
 * a lesson too, when every dev command is refused. */
export function Checks({ session }: { session: SessionStatus }) {
  const api = useApi();
  const polled = usePolled((): Promise<Result<Explanation>> => {
    const now = Date.now() / 1000;
    const back = Math.ceil(now - session.started_at) + 5;
    return api.explain(day(now), clockSeconds(now), Math.min(MAX_WINDOW_S, Math.max(1, back)));
  }, EVERY_MS);

  let body;
  if (polled.result === null) body = <p className="quiet">Loading…</p>;
  else if (!polled.result.ok) body = <p className="note warn">{errorText(polled.result)}</p>;
  else {
    const entries = polled.result.value.entries
      .filter((e) => e.session_id === session.id && isCheck(e))
      .reverse();
    body =
      entries.length === 0 ? (
        <p className="quiet">No checks yet.</p>
      ) : (
        <EntryTable entries={entries} />
      );
  }
  return (
    <section className="dev-checks" aria-labelledby="dev-checks-h">
      <h3 id="dev-checks-h">Checks and verdicts</h3>
      <p className="quiet">This session, newest first. Each model check opens to its tool calls.</p>
      {body}
    </section>
  );
}
