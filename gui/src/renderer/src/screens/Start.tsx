import { useState, type FormEvent } from "react";
import type { CompiledProfile, ProfileLists } from "../../../shared/api";
import { useApi } from "../api";
import type { ScreenProps } from "../nav";
import { editable, kept, ProfileEditor, type EditableLists } from "../session/ProfileEditor";
import { errorText, oneLine } from "../session/words";

type Phase = "idle" | "checking" | "compiling" | "starting";

interface Compiled {
  reply: CompiledProfile;
  lists: EditableLists;
}

/**
 * Start a session, as `warden start` does: the daemon is asked first (no point asking the
 * model for a profile it would refuse), then the model compiles a task profile the user
 * edits, then the session starts with the kept lists, or with none.
 */
export function StartScreen({ go }: ScreenProps) {
  const api = useApi();
  const [task, setTask] = useState("");
  const [minutes, setMinutes] = useState("45");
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
      setMessage("Give the task.");
      return null;
    }
    if (!Number.isInteger(n) || n < 1 || n > 1440) {
      setMessage("Minutes: a whole number from 1 to 1440.");
      return null;
    }
    return { task: text, minutes: n };
  };

  /** Whether the daemon is up with no session running; says why not. */
  const free = async (): Promise<boolean> => {
    setPhase("checking");
    const before = await api.status();
    if (!before.ok) {
      setMessage(errorText(before));
    } else if (before.value.session !== null) {
      const running = oneLine(before.value.session.task);
      setMessage(`A session is already running ("${running}"): end it on the Status tab first.`);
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
      go("status");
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

  return (
    <>
      <form onSubmit={(event) => void submit(event)}>
        <p>
          <label>
            Task{" "}
            <input
              type="text"
              size={50}
              maxLength={500}
              required
              value={task}
              onChange={(event) => {
                setTask(event.target.value);
                setCompiled(null); // it was compiled for the old task
              }}
            />
          </label>
        </p>
        <p>
          <label>
            Minutes{" "}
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
        </p>
        <p>
          <label>
            <input
              type="checkbox"
              checked={useProfile}
              onChange={(event) => setUseProfile(event.target.checked)}
            />{" "}
            Ask the model for a task profile
          </label>
        </p>
        <p>
          <button type="submit" disabled={busy}>
            {useProfile ? "Ask the model" : "Start"}
          </button>
        </p>
      </form>
      {phase === "compiling" ? <p>Asking the model…</p> : null}
      {message === null ? null : <p>{message}</p>}
      {useProfile && compiled !== null ? (
        <section aria-label="Task profile">
          <h2>
            Task profile for "{compiled.reply.profile.task}" ({compiled.reply.profile.minutes} min)
          </h2>
          {compiled.reply.compiled ? null : (
            <>
              <p>Couldn't compile a task profile: {compiled.reply.error ?? "no reason given"}</p>
              <p>The profile is empty: the agent will judge each app as it comes up.</p>
            </>
          )}
          <ProfileEditor
            lists={compiled.lists}
            disabled={busy}
            onChange={(lists) => setCompiled({ ...compiled, lists })}
          />
          <p>
            <button type="button" disabled={busy} onClick={startWithProfile}>
              Start
            </button>
          </p>
        </section>
      ) : null}
    </>
  );
}
