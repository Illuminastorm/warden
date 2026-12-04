import { useEffect, useRef, useState, type FormEvent } from "react";
import type { Entry, Explanation } from "../../../shared/api";
import { useApi } from "../api";
import { clockSeconds, day } from "../format";
import { EntryTable, EntryWhat } from "../history/Entries";
import {
  aroundText,
  clean,
  dayText,
  focusLine,
  ladderText,
  NAME_CHARS,
  quoted,
  sessionLine,
  sourceText,
  verdictText,
} from "../history/text";
import type { ScreenProps } from "../nav";

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const TIME = /^\d{2}:\d{2}(:\d{2})?$/;
const ARG = /^(\d{4}-\d{2}-\d{2})[ T](\d{2}:\d{2}(?::\d{2})?)$/;

/** Why a date, time or window can't be asked about; null when they can. */
function problem(date: string, time: string, windowS: string): string | null {
  if (!DATE.test(date)) return "Give a date as YYYY-MM-DD.";
  if (!TIME.test(time)) return "Give a time as HH:MM or HH:MM:SS.";
  const n = Number(windowS);
  if (!Number.isInteger(n) || n < 1 || n > 3600) return "The window is 1 to 3600 seconds.";
  return null;
}

/**
 * What Warden did around a moment, and why: `warden explain DATE TIME --window Ns`.
 * `arg` ("2026-12-03 10:04:31", from Summary) fills the form; without one it is now.
 * Either way it loads once when the tab opens, then on Explain.
 */
export function ExplainScreen({ arg }: ScreenProps) {
  const api = useApi();
  const [start] = useState(() => {
    const found = arg === null ? null : ARG.exec(arg.trim());
    if (found) return { date: found[1] ?? "", time: found[2] ?? "", bad: false };
    const now = Date.now() / 1000;
    return { date: day(now), time: clockSeconds(now), bad: arg !== null };
  });
  const [date, setDate] = useState(start.date);
  const [time, setTime] = useState(start.time);
  const [windowS, setWindowS] = useState("60");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(
    start.bad ? `Not a time: ${quoted(arg, 30)} (try 2026-12-03 10:42:05).` : null,
  );
  const [shown, setShown] = useState<Explanation | null>(null);
  const asked = useRef(0);

  const load = (d: string, t: string, w: string) => {
    const bad = problem(d, t, w);
    if (bad !== null) {
      setError(bad);
      return;
    }
    const n = ++asked.current;
    setBusy(true);
    void api.explain(d, t, Number(w)).then((r) => {
      if (n !== asked.current) return; // a newer question was asked
      setBusy(false);
      setError(r.ok ? null : r.error);
      setShown(r.ok ? r.value : null);
    });
  };
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    if (!start.bad) loadRef.current(start.date, start.time, "60");
  }, [start]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    load(date, time, windowS);
  };

  return (
    <>
      <form onSubmit={submit}>
        <label>
          Date <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </label>{" "}
        <label>
          Time <input type="time" step={1} value={time} onChange={(e) => setTime(e.target.value)} />
        </label>{" "}
        <label>
          Window (seconds){" "}
          <input
            type="number"
            min={1}
            max={3600}
            step={1}
            value={windowS}
            onChange={(e) => setWindowS(e.target.value)}
          />
        </label>{" "}
        <button type="submit" disabled={busy}>
          Explain
        </button>
      </form>
      {error !== null && <p role="alert">{error}</p>}
      {shown !== null && <ExplanationView x={shown} />}
    </>
  );
}

function ExplanationView({ x }: { x: Explanation }) {
  return (
    <>
      <p>
        {x.at !== null
          ? aroundText(x.at, x.since, x.until)
          : `From ${clockSeconds(x.since)} to ${clockSeconds(x.until)} on ${dayText(x.since)}.`}
      </p>
      {x.app !== null && <p>Only what concerns {quoted(x.app, NAME_CHARS)}.</p>}
      {x.session !== null ? (
        <p>{sessionLine(x.session)}</p>
      ) : (
        x.at !== null && <p>No session was running then.</p>
      )}
      {x.focus !== null && <p>{focusLine(x.focus)}</p>}

      {x.entries.length > 0 ? (
        <EntryTable entries={x.entries} />
      ) : (
        <>
          <p>
            Nothing happened between {clockSeconds(x.since)} and {clockSeconds(x.until)}.
          </p>
          <Nearest label="Before that" entry={x.before} />
          <Nearest label="After that" entry={x.after} />
        </>
      )}

      {x.origins.length > 0 && (
        <>
          <h2>Judged before this</h2>
          <table>
            <thead>
              <tr>
                <th>App</th>
                <th>Verdict</th>
                <th>Source</th>
                <th>At</th>
                <th>Reason</th>
              </tr>
            </thead>
            <tbody>
              {x.origins.map((o, i) => (
                <tr key={i}>
                  <td>{clean(o.name)}</td>
                  <td>{verdictText(o.verdict)}</td>
                  <td>{sourceText(o.source)}</td>
                  <td>{clockSeconds(o.ts)}</td>
                  <td>{quoted(o.reason)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}

      {x.ladders.length > 0 && (
        <>
          <h2>Ladder so far</h2>
          <table>
            <thead>
              <tr>
                <th>App</th>
                <th>Rungs</th>
              </tr>
            </thead>
            <tbody>
              {x.ladders.map((ladder, i) => (
                <tr key={i}>
                  <td>{clean(ladder.name)}</td>
                  <td>{ladderText(ladder)}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

/** The nearest entry before or after an empty window. */
function Nearest({ label, entry }: { label: string; entry: Entry | null }) {
  if (entry === null) return <p>{label}: nothing.</p>;
  return (
    <div>
      {label}, {dayText(entry.ts)} {clockSeconds(entry.ts)}: <EntryWhat entry={entry} />
    </div>
  );
}
