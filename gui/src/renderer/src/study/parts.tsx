import { useEffect, useRef, useState } from "react";
import type { Result, Status } from "../../../shared/api";
import { useApi } from "../api";
import { day } from "../format";
import { bySubject, lastDays, updateStudy, type StudyData } from "./store";
import { hours, Stroke, subjectOf } from "./ui";

/** Seconds since the epoch, ticking once a second while shown. */
export function useNow(clock: () => number = () => Date.now() / 1000): number {
  const [now, setNow] = useState(clock);
  const clockRef = useRef(clock);
  clockRef.current = clock;
  useEffect(() => {
    const timer = setInterval(() => setNow(clockRef.current()), 1000);
    return () => clearInterval(timer);
  }, []);
  return now;
}

/**
 * Closes log entries for Warden sessions that have ended: their length is what
 * `warden summary` measured, or (when the summary can't say) the time they had.
 * An entry younger than the status snapshot is left alone: that status predates it.
 */
export function useReconcile(status: Result<Status> | null, data: StudyData): void {
  const api = useApi();
  const pending = useRef(new Set<string>());
  useEffect(() => {
    if (status === null || !status.ok) return;
    const now = status.value.now;
    const running = status.value.session?.id ?? null;
    for (const entry of data.log) {
      if (entry.seconds !== null || entry.warden === null) continue;
      if (entry.warden === running || entry.start > now - 5) continue;
      if (pending.current.has(entry.id)) continue;
      pending.current.add(entry.id);
      void api.summary(day(entry.start)).then((reply) => {
        const found = reply.ok
          ? reply.value.sessions.find((s) => s.session_id === entry.warden)
          : undefined;
        if (found?.running) {
          pending.current.delete(entry.id);
          return;
        }
        const seconds = found
          ? Math.round(found.actual_s)
          : Math.round(Math.max(0, Math.min(now - entry.start, entry.plannedS)));
        updateStudy((d) => ({
          ...d,
          log: d.log.map((e) => (e.id === entry.id ? { ...e, seconds } : e)),
        }));
        pending.current.delete(entry.id);
      });
    }
  }, [api, status, data.log]);
}

/** Hours per subject over the last seven days, each as a highlighter stroke. */
export function WeekStrokes({ data, now }: { data: StudyData; now: number }) {
  const totals = bySubject(data.log, lastDays(7, now), now);
  const rows = [...totals]
    .filter(([, s]) => s >= 60)
    .map(([id, s]) => ({ subject: subjectOf(data.subjects, id === "" ? null : id), s }))
    .sort((a, b) => b.s - a.s);
  if (rows.length === 0) {
    return (
      <p className="quiet">Nothing logged this week yet. Your first session will show up here.</p>
    );
  }
  const most = rows[0]!.s;
  return (
    <ul className="strokes">
      {rows.map(({ subject, s }) => (
        <li key={subject?.id ?? ""}>
          <Stroke ink={subject?.ink ?? "none"} fraction={s / most}>
            {subject?.name ?? "No subject"}
          </Stroke>
          <span className="figure">{hours(s)}</span>
        </li>
      ))}
    </ul>
  );
}

/** The last seven days as circles, filled where something was studied. */
export function StreakDots({ totals, now }: { totals: Map<string, number>; now: number }) {
  const days = lastDays(7, now);
  return (
    <ol className="dots" aria-label="The last seven days">
      {days.map((d, i) => {
        const studied = (totals.get(d) ?? 0) >= 60;
        const name = new Date(`${d}T12:00:00`).toLocaleDateString("en-GB", { weekday: "short" });
        return (
          <li
            key={d}
            className={studied ? "on" : undefined}
            aria-current={i === 6 ? "date" : undefined}
          >
            <span className="dot" />
            <span className="dot-day">{name.slice(0, 2)}</span>
            <span className="sr-only">{studied ? "studied" : "no study"}</span>
          </li>
        );
      })}
    </ol>
  );
}
