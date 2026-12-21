import { useState, type FormEvent } from "react";
import type { SessionStatus, Status } from "../../../shared/api";
import { useApi } from "../api";
import { clock, countdown, day } from "../format";
import { usePolled } from "../hooks";
import type { ScreenProps } from "../nav";
import {
  dryRunLine,
  endedLine,
  errorText,
  overridesLine,
  stalledFor,
  stalledLine,
} from "../session/words";
import { StreakDots, useNow, useReconcile, WeekStrokes } from "../study/parts";
import {
  byDay,
  dueLabel,
  openTasks,
  openTimer,
  streak,
  updateStudy,
  useStudy,
  type StudyData,
  type StudyLog,
} from "../study/store";
import { hours, Stroke, SubjectName, subjectOf } from "../study/ui";
import { breaksLeftLine, PauseControls } from "../session/PauseControls";
import { StartScreen } from "./Start";

/**
 * The notebook's first page: start studying (with Warden or without), or, while a session
 * runs, that session; then today's goal, the week per subject, the streak and what's due.
 * `arg` is a task id from "Study this" on the Tasks page.
 */
export function TodayScreen({ arg, go }: ScreenProps) {
  const api = useApi();
  const data = useStudy();
  const now = useNow();
  const status = usePolled(() => api.status(), 1000);
  const [note, setNote] = useState<string | null>(null);
  useReconcile(status.result, data);

  const live = status.result?.ok ? status.result.value : null;
  const timer = openTimer(data);
  const fromTask = arg === null ? undefined : data.tasks.find((t) => t.id === arg);
  const totals = byDay(data.log, now);
  const today = day(now);
  const done = totals.get(today) ?? 0;
  const days = streak(data.log, now);

  return (
    <>
      <header className="page-head">
        <h1>Today</h1>
        <p className="date">
          {new Date(now * 1000).toLocaleDateString("en-GB", {
            weekday: "long",
            day: "numeric",
            month: "long",
          })}
        </p>
      </header>

      {note === null ? null : (
        <p className="note" role="status">
          {note}
        </p>
      )}

      {live?.session ? (
        <SessionPage
          key={live.session.id}
          status={live}
          session={live.session}
          entry={data.log.find((e) => e.warden === live.session?.id) ?? null}
          data={data}
          onEnded={setNote}
          onDone={status.refresh}
          onSee={() => go("status")}
        />
      ) : timer !== null ? (
        <TimerPage entry={timer} data={data} now={now} onEnded={setNote} />
      ) : status.result === null ? null : (
        <>
          <StartScreen
            key={fromTask?.id ?? ""}
            arg={null}
            go={go}
            initial={fromTask ? { task: fromTask.title, subjectId: fromTask.subjectId } : undefined}
            pauseRule={live?.pauses}
            onStarted={() => {
              setNote(null);
              status.refresh();
            }}
          />
          <WardenLine status={live} />
        </>
      )}

      {live?.session || timer !== null ? null : (
        <div className="columns">
          <div>
            <section aria-labelledby="goal-h">
              <h2 id="goal-h">Today's goal</h2>
              <p className="goal goal-line">
                <Stroke ink="yellow" fraction={done / (data.goalMinutes * 60)}>
                  <span className="big figure">{hours(done)}</span>
                  <span className="quiet"> of {hours(data.goalMinutes * 60)}</span>
                </Stroke>
              </p>
            </section>
            <section aria-labelledby="streak-h">
              <h2 id="streak-h">
                {days === 0 ? "Streak" : days === 1 ? "1-day streak" : `${days}-day streak`}
              </h2>
              {days === 0 ? <p className="quiet">Any study today starts one.</p> : null}
              <StreakDots totals={totals} now={now} />
            </section>
            <section aria-labelledby="week-h">
              <h2 id="week-h">This week</h2>
              <WeekStrokes data={data} now={now} />
            </section>
          </div>
          <section aria-labelledby="due-h">
            <h2 id="due-h">Due soon</h2>
            <DueSoon data={data} today={today} onAll={() => go("tasks")} />
          </section>
        </div>
      )}
    </>
  );
}

/** One line on Warden under the start block: ready, dry run, or not running. */
function WardenLine({ status }: { status: Status | null }) {
  if (status === null) {
    return (
      <p className="warden-line">
        <span className="state off" /> Warden isn't running. Study without it, or start it with{" "}
        <code>systemctl --user start warden</code>.
      </p>
    );
  }
  return (
    <p className="warden-line">
      <span className="state on" /> Warden is ready. {dryRunLine(status.dry_run)} You can end a
      session whenever you like.
    </p>
  );
}

function DueSoon({ data, today, onAll }: { data: StudyData; today: string; onAll: () => void }) {
  const tasks = openTasks(data.tasks).slice(0, 6);
  if (tasks.length === 0) {
    return (
      <>
        <p className="quiet">Nothing due. Add assignments and deadlines on the Tasks page.</p>
        <button type="button" className="link" onClick={onAll}>
          Add a task
        </button>
      </>
    );
  }
  return (
    <>
      <ul className="checklist">
        {tasks.map((t) => (
          <li key={t.id}>
            <label className="check">
              <input
                type="checkbox"
                checked={t.done}
                onChange={() =>
                  updateStudy((d) => ({
                    ...d,
                    tasks: d.tasks.map((x) => (x.id === t.id ? { ...x, done: true } : x)),
                  }))
                }
              />
              {t.title}
            </label>
            {t.due === null ? null : (
              <span className={t.due < today ? "due late" : "due"}>{dueLabel(t.due, today)}</span>
            )}
          </li>
        ))}
      </ul>
      <button type="button" className="link" onClick={onAll}>
        All tasks
      </button>
    </>
  );
}

/** While Warden keeps a session, the page is that session. */
function SessionPage({
  status,
  session,
  entry,
  data,
  onEnded,
  onDone,
  onSee,
}: {
  status: Status;
  session: SessionStatus;
  entry: StudyLog | null;
  data: StudyData;
  onEnded: (note: string) => void;
  onDone: () => void;
  onSee: () => void;
}) {
  const api = useApi();
  const [ending, setEnding] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const quiet = stalledFor(status);
  const onBreak =
    session.paused_until == null ? null : Math.max(0, session.paused_until - status.now);
  const subject = entry === null ? null : subjectOf(data.subjects, entry.subjectId);

  const end = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const { task, remaining_s } = session;
    setBusy(true);
    const reply = await api.end(reason.trim());
    setBusy(false);
    if (!reply.ok) onEnded(errorText(reply));
    else onEnded(reply.value.stopped ? endedLine(task, remaining_s) : "No session is running.");
    onDone();
  };

  return (
    <section className="session-page" aria-label="Session">
      <span className="tape" aria-hidden="true" />
      <h2 className="session-task">{session.task}</h2>
      <p>
        <SubjectName subject={subject} />{" "}
        <span className="quiet">
          ·{" "}
          {onBreak === null ? "Warden is keeping you on it" : "On a break: Warden watches nothing"}
        </span>
      </p>
      {onBreak === null ? (
        <p className="countdown">
          <span className="figure">{countdown(session.remaining_s)}</span>
          <span className="quiet"> left, until {clock(session.ends_at)}</span>
        </p>
      ) : (
        <>
          <p className="countdown">
            <span className="figure">{countdown(onBreak)}</span>
            <span className="quiet">
              {" "}
              of your break left, back at {clock(session.paused_until!)}
            </span>
          </p>
          <p className="quiet">
            Then {countdown(session.remaining_s)} of the session, until {clock(session.ends_at)}.
          </p>
        </>
      )}
      <div className="drain" aria-hidden="true">
        <Stroke
          ink={subject?.ink ?? "yellow"}
          fraction={session.remaining_s / (session.minutes * 60)}
        >
          {" "}
        </Stroke>
      </div>
      <p className="quiet">
        {overridesLine(session.overrides_left, session.overrides_max)} ·{" "}
        {breaksLeftLine(session) === null ? null : <>{breaksLeftLine(session)} · </>}
        {dryRunLine(status.dry_run)}
      </p>
      {quiet === null ? null : <p className="note warn">{stalledLine(quiet)}</p>}
      {ending ? (
        <form className="end-form" onSubmit={(event) => void end(event)}>
          <label className="field grow">
            <span className="field-label">Why are you ending early? (optional)</span>
            <input
              type="text"
              maxLength={500}
              value={reason}
              autoFocus
              onChange={(event) => setReason(event.target.value)}
            />
          </label>
          <button type="submit" className="primary" disabled={busy}>
            End session
          </button>
          <button type="button" disabled={busy} onClick={() => setEnding(false)}>
            Keep going
          </button>
        </form>
      ) : (
        <p className="actions">
          <PauseControls session={session} onNote={onEnded} onDone={onDone} />
          <button type="button" onClick={() => setEnding(true)}>
            End session
          </button>
          <button type="button" className="link" onClick={onSee}>
            What Warden sees
          </button>
        </p>
      )}
    </section>
  );
}

/** Studying without Warden: the window's own timer, nothing watched. */
function TimerPage({
  entry,
  data,
  now,
  onEnded,
}: {
  entry: StudyLog;
  data: StudyData;
  now: number;
  onEnded: (note: string) => void;
}) {
  const elapsed = Math.max(0, now - entry.start);
  const left = entry.plannedS - elapsed;
  const finish = () => {
    const seconds = Math.round(Math.min(elapsed, entry.plannedS));
    updateStudy((d) => ({
      ...d,
      log: d.log.map((e) => (e.id === entry.id ? { ...e, seconds } : e)),
    }));
    onEnded(`Logged ${hours(seconds)} of "${entry.task}".`);
  };
  return (
    <section className="session-page" aria-label="Timer">
      <span className="tape" aria-hidden="true" />
      <h2 className="session-task">{entry.task}</h2>
      <p>
        <SubjectName subject={subjectOf(data.subjects, entry.subjectId)} />{" "}
        <span className="quiet">· on your own, Warden isn't watching</span>
      </p>
      <p className="countdown">
        <span className="figure">{left > 0 ? countdown(left) : "0:00"}</span>
        <span className="quiet">{left > 0 ? " left" : " Time's up. Nice work."}</span>
      </p>
      <div className="drain" aria-hidden="true">
        <Stroke
          ink={subjectOf(data.subjects, entry.subjectId)?.ink ?? "yellow"}
          fraction={Math.max(0, left) / entry.plannedS}
        >
          {" "}
        </Stroke>
      </div>
      <p className="actions">
        <button type="button" className={left > 0 ? undefined : "primary"} onClick={finish}>
          {left > 0 ? "Stop and log it" : "Log it"}
        </button>
      </p>
    </section>
  );
}
