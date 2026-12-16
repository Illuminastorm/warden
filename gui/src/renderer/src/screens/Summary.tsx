import { useEffect, useRef, useState, type FormEvent, type ReactNode } from "react";
import type {
  DaySummary,
  Distraction,
  OverrideItem,
  Result,
  SessionSummary,
  TimeSplit,
  WardenApi,
} from "../../../shared/api";
import { useApi } from "../api";
import { clockSeconds, day } from "../format";
import {
  actionsText,
  clean,
  dateText,
  lengthText,
  overrideItemText,
  overridesText,
  passText,
  quoted,
  sessionHead,
  span,
  timeText,
  totalLengthText,
  wakesText,
} from "../history/text";
import type { ScreenProps } from "../nav";

const DATE = /^\d{4}-\d{2}-\d{2}$/;
const UNKNOWN_NOTE_S = 30;
const WIDEST_S = 3600; // the widest window explain takes, either side

/** The Explain tab's `arg` for a moment: "2026-12-03 10:04:31", local time. */
function moment(ts: number): string {
  return `${day(ts)} ${clockSeconds(ts)}`;
}

/**
 * When one of `keys` was first judged off task in `session`: a distraction has no time of
 * its own in the summary, so it is looked up in the session's log with explain(), an hour
 * either side at a time. The session's start when no such verdict is found.
 */
async function offSince(
  api: WardenApi,
  session: SessionSummary,
  keys: string[],
): Promise<Result<number>> {
  for (let since = Math.floor(session.started_at); since <= session.end; since += 2 * WIDEST_S) {
    const at = since + WIDEST_S;
    const r = await api.explain(day(at), clockSeconds(at), WIDEST_S);
    if (!r.ok) return r;
    const hit = r.value.entries.find(
      (e) =>
        e.kind === "verdict" &&
        e.session_id === session.session_id &&
        e.verdict === "off" &&
        keys.includes(e.key),
    );
    if (hit) return { ok: true, value: hit.ts };
  }
  return { ok: true, value: session.started_at };
}

/** A day's sessions at a glance: `warden summary --date D`. */
export function SummaryScreen({ go }: ScreenProps) {
  const api = useApi();
  const [today] = useState(() => day(Date.now() / 1000));
  const [date, setDate] = useState(today);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [shown, setShown] = useState<DaySummary | null>(null);
  const asked = useRef(0);

  const load = (d: string) => {
    if (!DATE.test(d)) {
      setError("Give a date as YYYY-MM-DD.");
      return;
    }
    const n = ++asked.current;
    setBusy(true);
    void api.summary(d).then((r) => {
      if (n !== asked.current) return; // a newer day was asked for
      setBusy(false);
      setError(r.ok ? null : r.error);
      setShown(r.ok ? r.value : null);
    });
  };
  const loadRef = useRef(load);
  loadRef.current = load;

  useEffect(() => {
    loadRef.current(today);
  }, [today]);

  const submit = (event: FormEvent) => {
    event.preventDefault();
    load(date);
  };

  /** Explain at the time a distraction was first judged off task. */
  const explainDistraction = (sessions: SessionSummary[], d: Distraction) => {
    const session = sessions.find((s) =>
      s.distractions.some((sd) => sd.keys.some((k) => d.keys.includes(k))),
    );
    if (session === undefined) return;
    setBusy(true);
    void offSince(api, session, d.keys).then((r) => {
      setBusy(false);
      if (r.ok) go("explain", moment(r.value));
      else setError(r.error);
    });
  };

  return (
    <>
      <form onSubmit={submit}>
        <label>
          Date <input type="date" value={date} onChange={(e) => setDate(e.target.value)} />
        </label>{" "}
        <button type="submit" disabled={busy}>
          Show
        </button>
      </form>
      {error !== null && <p role="alert">{error}</p>}
      {shown !== null && (
        <DayView
          summary={shown}
          busy={busy}
          onExplainAt={(ts) => go("explain", moment(ts))}
          onExplainDistraction={explainDistraction}
        />
      )}
    </>
  );
}

interface Links {
  busy: boolean;
  onExplainAt: (ts: number) => void;
  onExplainDistraction: (sessions: SessionSummary[], d: Distraction) => void;
}

function DayView({ summary, ...links }: { summary: DaySummary } & Links) {
  const count = summary.sessions.length;
  const when = summary.date === null ? null : dateText(summary.date);
  if (when !== null && count === 0) return <p>No sessions on {when}.</p>;
  const total = summary.total;
  const explain = (d: Distraction) => links.onExplainDistraction(summary.sessions, d);
  return (
    <>
      <p>
        {when === null
          ? "Warden summary for one session."
          : `Warden summary for ${when}: ${count} session${count === 1 ? "" : "s"}.`}
      </p>
      {summary.sessions.map((s) => (
        <section key={s.session_id}>
          <h2>
            <SplitHead text={sessionHead(s)} />
          </h2>
          <table>
            <tbody>
              <Row name="Length">{lengthText(s)}</Row>
              <Row name="Time">
                <TimeLines split={s.time} length={s.actual_s} />
                {s.method === "running" && (
                  <div>No focus adapter: time is counted by what was running.</div>
                )}
              </Row>
              <Row name="Actions">{actionsText(s.actions)}</Row>
              <Row name="Overrides">{overridesText(s.overrides)}</Row>
              <Row name="Agent">{wakesText(s.wakes)}</Row>
            </tbody>
          </table>
          <Distractions found={s.distractions} busy={links.busy} onExplain={explain} />
          {s.overrides.items.length > 0 && <OverrideItems items={s.overrides.items} {...links} />}
        </section>
      ))}
      {count > 1 && (
        <section>
          <h2>Total: {total.sessions} sessions</h2>
          <table>
            <tbody>
              <Row name="Length">{totalLengthText(total.planned_s, total.actual_s)}</Row>
              <Row name="Time">
                <TimeLines split={total.time} length={total.actual_s} />
              </Row>
              <Row name="Actions">{actionsText(total.actions)}</Row>
              <Row name="Overrides">{overridesText(total.overrides)}</Row>
              <Row name="Agent">{wakesText(total.wakes)}</Row>
            </tbody>
          </table>
          <Distractions found={total.distractions} busy={links.busy} onExplain={explain} />
        </section>
      )}
      {total.time.unknown_s >= UNKNOWN_NOTE_S && (
        <p>Unknown is time Warden can't count: nothing judged yet, unsure, or not watching.</p>
      )}
    </>
  );
}

function Row({ name, children }: { name: string; children: ReactNode }) {
  return (
    <tr>
      <th scope="row">{name}</th>
      <td>{children}</td>
    </tr>
  );
}

function TimeLines({ split, length }: { split: TimeSplit; length: number }) {
  const pass = passText(split);
  return (
    <>
      <div>{timeText(split, length)}</div>
      {pass !== null && <div>{pass}</div>}
    </>
  );
}

function Distractions(props: {
  found: Distraction[];
  busy: boolean;
  onExplain: (d: Distraction) => void;
}) {
  if (!props.found.length) return <p>No distractions.</p>;
  return (
    <>
      <h3>Distractions</h3>
      <table>
        <thead>
          <tr>
            <th>App or site</th>
            <th>Off task</th>
            <th>Episodes</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {props.found.map((d) => (
            <tr key={d.keys.join(" ")}>
              <td>{clean(d.name)}</td>
              <td>{span(d.off_s)}</td>
              <td>{d.episodes}</td>
              <td>
                <button type="button" disabled={props.busy} onClick={() => props.onExplain(d)}>
                  Explain
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function OverrideItems(props: { items: OverrideItem[] } & Links) {
  return (
    <>
      <h3>Overrides</h3>
      <table>
        <thead>
          <tr>
            <th>Time</th>
            <th>Decision</th>
            <th>Reason</th>
            <th></th>
          </tr>
        </thead>
        <tbody>
          {props.items.map((item, i) => (
            <tr key={i}>
              <td>{clockSeconds(item.ts)}</td>
              <td>{overrideItemText(item)}</td>
              <td>{quoted(item.reason)}</td>
              <td>
                <button
                  type="button"
                  disabled={props.busy}
                  onClick={() => props.onExplainAt(item.ts)}
                >
                  Explain
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

/** The task in the heading's hand; the id and times after it in plain figures. */
function SplitHead({ text }: { text: string }) {
  const at = text.indexOf('" (') + 1;
  if (at <= 0) return <>{text}</>;
  return (
    <>
      {text.slice(0, at)} <span className="head-meta">{text.slice(at + 1)}</span>
    </>
  );
}
