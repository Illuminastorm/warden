import { useState, type FormEvent } from "react";
import type { CompiledProfile, PauseRule, ProfileLists } from "../../../shared/api";
import { useApi } from "../api";
import type { ScreenProps } from "../nav";
import { editable, kept, ProfileEditor, type EditableLists } from "../session/ProfileEditor";
import { errorText, oneLine } from "../session/words";
import { newId, updateStudy, useStudy } from "../study/store";
import { SubjectSelect } from "../study/ui";
import { breaksHint } from "../session/PauseControls";

type Phase = "idle" | "checking" | "compiling" | "starting";

interface Compiled {
  reply: CompiledProfile;
  lists: EditableLists;
}

export interface StartProps extends ScreenProps {
  /** What to fill in first, e.g. from "Study this" on a task. */
  initial?: { task: string; subjectId: string | null };
  /** Called once a session or a timer has started. */
  onStarted?: () => void;
  /** Seconds since the epoch; the tests pass it. */
  clock?: () => number;
  /** The daemon's break rule, for the hint under the minutes; the default without one. */
  pauseRule?: PauseRule;
}

/**
 * Start studying. With Warden, as `warden start` does: the daemon is asked first (no point
 * asking the model for a profile it would refuse), then the model compiles a task profile
 * the user edits, then the session starts with the kept lists, or with none. Without
 * Warden, the window's own timer starts and nothing is watched. Either way the study log
 * gets an entry under the chosen subject.
 */
export function StartScreen({
  initial,
  onStarted,
  clock = () => Date.now() / 1000,
  pauseRule,
}: StartProps) {
  const api = useApi();
  const { subjects } = useStudy();
  const [task, setTask] = useState(initial?.task ?? "");
  const [minutes, setMinutes] = useState("45");
  const [subjectId, setSubjectId] = useState(
    initial?.subjectId && subjects.some((s) => s.id === initial.subjectId) ? initial.subjectId : "",
  );
  const [useProfile, setUseProfile] = useState(true);
  const [phase, setPhase] = useState<Phase>("idle");
  const [message, setMessage] = useState<string | null>(null);
  const [compiled, setCompiled] = useState<Compiled | null>(null);
  const busy = phase !== "idle";

  /** The task and minutes, or null after saying what's wrong with them. */
  const read = (): { task: string; minutes: number } | null => {
    const text = task.trim();
    const n = Number(minutes);
    if (text === "") {
      setMessage("Say what you'll study.");
      return null;
    }
    if (!Number.isInteger(n) || n < 1 || n > 1440) {
      setMessage("Minutes: a whole number from 1 to 1440.");
      return null;
    }
    return { task: text, minutes: n };
  };

  const log = (what: { task: string; minutes: number }, warden: string | null) => {
    updateStudy((data) => ({
      ...data,
      log: [
        ...data.log,
        {
          id: newId(),
          subjectId: subjectId === "" ? null : subjectId,
          task: what.task,
          start: clock(),
          plannedS: what.minutes * 60,
          seconds: null,
          warden,
        },
      ],
    }));
  };

  /** Whether the daemon is up with no session running; says why not. */
  const free = async (): Promise<boolean> => {
    setPhase("checking");
    const before = await api.status();
    if (!before.ok) {
      setMessage(
        before.notRunning
          ? `${errorText(before)} You can still study without it.`
          : errorText(before),
      );
    } else if (before.value.session !== null) {
      const running = oneLine(before.value.session.task);
      setMessage(`A session is already running ("${running}"): end it first.`);
    } else {
      return true;
    }
    setPhase("idle");
    return false;
  };

  const start = async (what: { task: string; minutes: number }, profile: ProfileLists | null) => {
    setPhase("starting");
    const reply = await api.start(what.task, what.minutes, profile);
    if (reply.ok) {
      log(what, reply.value.session?.id ?? "unknown");
      setPhase("idle");
      onStarted?.();
      return;
    }
    setMessage(errorText(reply));
    setPhase("idle");
  };

  const submit = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const what = read();
    if (what === null) return;
    setMessage(null);
    if (!(await free())) return;
    if (!useProfile) {
      await start(what, null);
      return;
    }
    setPhase("compiling");
    const reply = await api.compileProfile(what.task, what.minutes);
    setPhase("idle");
    if (!reply.ok) {
      setMessage(errorText(reply));
      return;
    }
    setCompiled({ reply: reply.value, lists: editable(reply.value.profile) });
  };

  const startWithProfile = () => {
    if (busy || compiled === null) return;
    const what = read();
    if (what === null) return;
    setMessage(null);
    void start(what, kept(compiled.lists));
  };

  const withoutWarden = () => {
    if (busy) return;
    const what = read();
    if (what === null) return;
    setMessage(null);
    log(what, null);
    onStarted?.();
  };

  return (
    <section className="start" aria-label="Start studying">
      <span className="tape" aria-hidden="true" />
      <form className="start-row" onSubmit={(event) => void submit(event)}>
        <label className="field grow">
          <span className="field-label">What will you study?</span>
          <input
            type="text"
            maxLength={500}
            required
            placeholder="Problem set 6: eigenvalues"
            value={task}
            onChange={(event) => {
              setTask(event.target.value);
              setCompiled(null); // it was compiled for the old task
            }}
          />
        </label>
        <label className="field minutes">
          <span className="field-label">Minutes</span>
          <input
            type="number"
            min={1}
            max={1440}
            step={1}
            required
            value={minutes}
            onChange={(event) => setMinutes(event.target.value)}
          />
        </label>
        <SubjectSelect subjects={subjects} value={subjectId} onChange={setSubjectId} />
        <button type="submit" className="primary" disabled={busy}>
          Start with Warden
        </button>
      </form>
      {Number.isInteger(Number(minutes)) && Number(minutes) >= 1 ? (
        <p className="quiet">{breaksHint(Number(minutes), pauseRule)}</p>
      ) : null}
      <div className="start-options">
        <label className="check">
          <input
            type="checkbox"
            checked={useProfile}
            onChange={(event) => setUseProfile(event.target.checked)}
          />
          Ask the model for a task profile first
        </label>
        <button type="button" className="link" disabled={busy} onClick={withoutWarden}>
          Study without Warden
        </button>
      </div>
      {phase === "compiling" ? (
        <p className="note" role="status">
          Asking the model what belongs to this task…
        </p>
      ) : null}
      {message === null ? null : (
        <p className="note warn" role="alert">
          {message}
        </p>
      )}
      {useProfile && compiled !== null ? (
        <section className="profile" aria-label="Task profile">
          <h2>
            Task profile for "{compiled.reply.profile.task}" ({compiled.reply.profile.minutes} min)
          </h2>
          {compiled.reply.compiled ? (
            <p className="quiet">
              Untick anything that doesn't belong, add what's missing, then start.
            </p>
          ) : (
            <>
              <p>Couldn't compile a task profile: {compiled.reply.error ?? "no reason given"}</p>
              <p>The profile is empty: the agent will judge each app as it comes up.</p>
            </>
          )}
          <div className="profile-lists">
            <ProfileEditor
              lists={compiled.lists}
              disabled={busy}
              onChange={(lists) => setCompiled({ ...compiled, lists })}
            />
          </div>
          <p>
            <button type="button" className="primary" disabled={busy} onClick={startWithProfile}>
              Start
            </button>
          </p>
        </section>
      ) : null}
    </section>
  );
}
