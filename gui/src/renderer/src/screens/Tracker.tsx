import { useState, type CSSProperties, type FormEvent } from "react";
import { day } from "../format";
import type { ScreenProps } from "../nav";
import { useNow, WeekStrokes } from "../study/parts";
import {
  bestStreak,
  byDay,
  INKS,
  lastDays,
  newId,
  secondsOf,
  streak,
  updateStudy,
  useStudy,
  type Ink,
  type StudyData,
} from "../study/store";
import { hours, SubjectName, SubjectSelect, subjectOf } from "../study/ui";

/** Study time per day and subject, the streak, the daily goal, the subjects and the log. */
export function TrackerScreen(_: ScreenProps) {
  const data = useStudy();
  const now = useNow();
  const totals = byDay(data.log, now);
  const current = streak(data.log, now);
  const best = bestStreak(data.log, now);

  return (
    <>
      <header className="page-head">
        <h1>Tracker</h1>
      </header>
      <div className="columns wide-left">
        <div>
          <section aria-labelledby="days-h">
            <h2 id="days-h">The last seven days</h2>
            <DayChart data={data} now={now} />
            <p className="chart-note quiet">Your daily goal ({hours(data.goalMinutes * 60)})</p>
          </section>
          <section aria-labelledby="subj-h">
            <h2 id="subj-h">By subject, this week</h2>
            <WeekStrokes data={data} now={now} />
          </section>
          <section aria-labelledby="streak-h">
            <h2 id="streak-h">Streak</h2>
            <p className="goal">
              <span className="big figure">{current}</span>
              <span className="quiet">
                {" "}
                {current === 1 ? "day" : "days"} in a row · best {best}
              </span>
            </p>
            <Calendar totals={totals} now={now} />
          </section>
        </div>
        <div>
          <Goal minutes={data.goalMinutes} />
          <Subjects data={data} />
          <AddTime data={data} />
        </div>
      </div>
      <Log data={data} now={now} />
    </>
  );
}

/** One row per day: subject strokes laid end to end, and a mark where the goal is. */
function DayChart({ data, now }: { data: StudyData; now: number }) {
  const days = lastDays(7, now);
  const perDay = days.map((d) => {
    const parts = new Map<string, number>();
    for (const e of data.log) {
      if (day(e.start) !== d) continue;
      const key = e.subjectId ?? "";
      parts.set(key, (parts.get(key) ?? 0) + secondsOf(e, now));
    }
    return { d, parts, total: [...parts.values()].reduce((a, b) => a + b, 0) };
  });
  const goal = data.goalMinutes * 60;
  const scale = Math.max(goal, ...perDay.map((p) => p.total)) * 1.05;
  return (
    <ol className="day-chart" style={{ "--goal": `${(goal / scale) * 100}%` } as CSSProperties}>
      {perDay.map(({ d, parts, total }, i) => (
        <li key={d}>
          <span className="day-name">
            {i === 6
              ? "Today"
              : new Date(`${d}T12:00:00`).toLocaleDateString("en-GB", {
                  weekday: "short",
                  day: "numeric",
                })}
          </span>
          <span className="day-track">
            {[...parts].map(([id, s]) => (
              <span
                key={id}
                className="seg"
                data-ink={subjectOf(data.subjects, id || null)?.ink ?? "none"}
                style={{ width: `${(s / scale) * 100}%` }}
                title={`${subjectOf(data.subjects, id || null)?.name ?? "No subject"}: ${hours(s)}`}
              />
            ))}
            <span className="goal-mark" aria-hidden="true" />
          </span>
          <span className="figure">{total >= 60 ? hours(total) : ""}</span>
        </li>
      ))}
    </ol>
  );
}

/** Five weeks of days, Monday first, filled where something was studied. */
function Calendar({ totals, now }: { totals: Map<string, number>; now: number }) {
  const today = new Date(now * 1000);
  const offset = (today.getDay() + 6) % 7; // days since Monday
  const days = lastDays(28 + offset + 1, now);
  return (
    <div className="calendar" role="img" aria-label="Study days over the last five weeks">
      {["Mo", "Tu", "We", "Th", "Fr", "Sa", "Su"].map((n) => (
        <span key={n} className="cal-head">
          {n}
        </span>
      ))}
      {days.map((d, i) => (
        <span
          key={d}
          className={`cal-day${(totals.get(d) ?? 0) >= 60 ? " on" : ""}${i === days.length - 1 ? " today" : ""}`}
        />
      ))}
    </div>
  );
}

function Goal({ minutes }: { minutes: number }) {
  const [value, setValue] = useState(String(minutes));
  const [saved, setSaved] = useState(false);
  const save = (event: FormEvent) => {
    event.preventDefault();
    const n = Number(value);
    if (!Number.isInteger(n) || n < 5 || n > 1440) return;
    updateStudy((d) => ({ ...d, goalMinutes: n }));
    setSaved(true);
  };
  return (
    <section aria-labelledby="goal-set-h">
      <h2 id="goal-set-h">Daily goal</h2>
      <form className="inline-form" onSubmit={save}>
        <label className="field minutes">
          <span className="field-label">Minutes a day</span>
          <input
            type="number"
            min={5}
            max={1440}
            step={5}
            value={value}
            onChange={(e) => {
              setValue(e.target.value);
              setSaved(false);
            }}
          />
        </label>
        <button type="submit">Save</button>
        {saved ? <span className="quiet">Saved.</span> : null}
      </form>
    </section>
  );
}

function Subjects({ data }: { data: StudyData }) {
  const [name, setName] = useState("");
  const add = (event: FormEvent) => {
    event.preventDefault();
    const text = name.trim();
    if (text === "") return;
    const used = new Set(data.subjects.map((s) => s.ink));
    const ink: Ink = INKS.find((i) => !used.has(i)) ?? INKS[data.subjects.length % INKS.length]!;
    updateStudy((d) => ({ ...d, subjects: [...d.subjects, { id: newId(), name: text, ink }] }));
    setName("");
  };
  const recolour = (id: string, ink: Ink) =>
    updateStudy((d) => ({
      ...d,
      subjects: d.subjects.map((s) => (s.id === id ? { ...s, ink } : s)),
    }));
  const remove = (id: string) =>
    updateStudy((d) => ({ ...d, subjects: d.subjects.filter((s) => s.id !== id) }));

  return (
    <section aria-labelledby="subjects-h">
      <h2 id="subjects-h">Subjects</h2>
      {data.subjects.length === 0 ? (
        <p className="quiet">Add the courses you study; each gets its own highlighter.</p>
      ) : (
        <ul className="subject-list">
          {data.subjects.map((s) => (
            <li key={s.id}>
              <SubjectName subject={s} />
              <span className="inks" role="radiogroup" aria-label={`Colour for ${s.name}`}>
                {INKS.map((ink) => (
                  <input
                    key={ink}
                    type="radio"
                    name={`ink-${s.id}`}
                    className="ink"
                    data-ink={ink}
                    aria-label={ink}
                    checked={s.ink === ink}
                    onChange={() => recolour(s.id, ink)}
                  />
                ))}
              </span>
              <button
                type="button"
                className="link quiet-link"
                aria-label={`Remove ${s.name}`}
                onClick={() => remove(s.id)}
              >
                Remove
              </button>
            </li>
          ))}
        </ul>
      )}
      <form className="inline-form" onSubmit={add}>
        <label className="field grow">
          <span className="field-label">New subject</span>
          <input
            type="text"
            maxLength={60}
            placeholder="Music Theory"
            value={name}
            onChange={(e) => setName(e.target.value)}
          />
        </label>
        <button type="submit">Add</button>
      </form>
    </section>
  );
}

/** Time studied away from the computer, or before Warden. */
function AddTime({ data }: { data: StudyData }) {
  const [subjectId, setSubjectId] = useState("");
  const [minutes, setMinutes] = useState("30");
  const [when, setWhen] = useState(day(Date.now() / 1000));
  const [note, setNote] = useState<string | null>(null);
  const add = (event: FormEvent) => {
    event.preventDefault();
    const n = Number(minutes);
    if (!Number.isInteger(n) || n < 1 || n > 1440 || when === "") {
      setNote("Minutes: a whole number from 1 to 1440, on a date.");
      return;
    }
    const start = Date.parse(`${when}T12:00:00`) / 1000;
    updateStudy((d) => ({
      ...d,
      log: [
        ...d.log,
        {
          id: newId(),
          subjectId: subjectId || null,
          task: "Logged by hand",
          start,
          plannedS: n * 60,
          seconds: n * 60,
          warden: null,
        },
      ],
    }));
    setNote(`Added ${n} min.`);
  };
  return (
    <section aria-labelledby="addtime-h">
      <h2 id="addtime-h">Add time by hand</h2>
      <form className="inline-form wrap" onSubmit={add}>
        <SubjectSelect subjects={data.subjects} value={subjectId} onChange={setSubjectId} />
        <label className="field minutes">
          <span className="field-label">Minutes</span>
          <input
            type="number"
            min={1}
            max={1440}
            value={minutes}
            onChange={(e) => setMinutes(e.target.value)}
          />
        </label>
        <label className="field">
          <span className="field-label">Day</span>
          <input type="date" value={when} onChange={(e) => setWhen(e.target.value)} />
        </label>
        <button type="submit">Add</button>
      </form>
      {note === null ? null : <p className="quiet">{note}</p>}
    </section>
  );
}

function Log({ data, now }: { data: StudyData; now: number }) {
  const entries = [...data.log].sort((a, b) => b.start - a.start).slice(0, 20);
  if (entries.length === 0) return null;
  const remove = (id: string) =>
    updateStudy((d) => ({ ...d, log: d.log.filter((e) => e.id !== id) }));
  return (
    <section aria-labelledby="log-h">
      <h2 id="log-h">Study log</h2>
      <table className="log">
        <thead>
          <tr>
            <th scope="col">Day</th>
            <th scope="col">Subject</th>
            <th scope="col">What</th>
            <th scope="col" className="num">
              Time
            </th>
            <th scope="col">How</th>
            <th scope="col">
              <span className="sr-only">Actions</span>
            </th>
          </tr>
        </thead>
        <tbody>
          {entries.map((e) => (
            <tr key={e.id}>
              <td className="figure">{day(e.start)}</td>
              <td>
                <SubjectName subject={subjectOf(data.subjects, e.subjectId)} />
              </td>
              <td>{e.task}</td>
              <td className="num figure">
                {e.seconds === null ? `${hours(secondsOf(e, now))} so far` : hours(e.seconds)}
              </td>
              <td className="quiet">{e.warden === null ? "On your own" : "With Warden"}</td>
              <td>
                {e.seconds === null ? null : (
                  <button
                    type="button"
                    className="link quiet-link"
                    aria-label={`Delete ${e.task} on ${day(e.start)}`}
                    onClick={() => remove(e.id)}
                  >
                    Delete
                  </button>
                )}
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </section>
  );
}
