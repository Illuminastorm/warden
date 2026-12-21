import { useState, type FormEvent } from "react";
import type { SessionStatus, Status } from "../../../shared/api";
import { useApi } from "../api";
import { clock, countdown } from "../format";
import { usePolled } from "../hooks";
import type { ScreenProps } from "../nav";
import { AppTable } from "../session/AppTable";
import {
  browserLine,
  dryRunLine,
  endedLine,
  errorText,
  focusLine,
  modelLine,
  overridesLine,
  stalledFor,
  stalledLine,
} from "../session/words";
import { breaksLeftLine, PauseControls, pausedLine } from "../session/PauseControls";

/**
 * What Warden knows now, as `warden status` says it, and the app table: polls `status`
 * every second and `apps` every 2 s. A session can be ended from here, and a blocked app
 * sent to the Override tab.
 */
export function StatusScreen({ go }: ScreenProps) {
  const api = useApi();
  const status = usePolled(() => api.status(), 1000);
  const apps = usePolled(() => api.apps(), 2000);
  const [note, setNote] = useState<string | null>(null);

  const refresh = () => {
    status.refresh();
    apps.refresh();
  };

  const result = status.result;
  if (result === null) return null;
  if (!result.ok) {
    return (
      <>
        <p>{errorText(result)}</p>
        {note === null ? null : <p>{note}</p>}
      </>
    );
  }
  const now = result.value;
  return (
    <>
      <Header status={now} />
      {note === null ? null : <p>{note}</p>}
      {now.session === null ? (
        <>
          <p>No session.</p>
          <button type="button" onClick={() => go("today")}>
            Start a session
          </button>
        </>
      ) : (
        <>
          <Session
            key={now.session.id}
            status={now}
            session={now.session}
            onEnded={setNote}
            onDone={refresh}
          />
          <h2>Apps</h2>
          {apps.result === null ? null : apps.result.ok ? (
            <AppTable
              apps={apps.result.value.apps}
              blocked={new Set(now.session.blocked.map((b) => b.key))}
              dryRun={now.dry_run}
              onAsk={(key) => go("override", key)}
            />
          ) : (
            <p>{errorText(apps.result)}</p>
          )}
        </>
      )}
    </>
  );
}

function Header({ status }: { status: Status }) {
  return (
    <section aria-label="Warden">
      <div>Warden is running (pid {status.pid}).</div>
      <div>{dryRunLine(status.dry_run)}</div>
      <div>{modelLine(status.model)}</div>
      <div>{focusLine(status.focus_adapter)}</div>
      <div>{browserLine(status.browser)}</div>
    </section>
  );
}

function Session({
  status,
  session,
  onEnded,
  onDone,
}: {
  status: Status;
  session: SessionStatus;
  onEnded: (note: string) => void;
  onDone: () => void;
}) {
  const api = useApi();
  const [ending, setEnding] = useState(false);
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const quiet = stalledFor(status);

  const end = async (event: FormEvent) => {
    event.preventDefault();
    if (busy) return;
    const { task, remaining_s } = session;
    setBusy(true);
    const reply = await api.end(reason.trim());
    setBusy(false);
    if (!reply.ok) {
      onEnded(errorText(reply));
    } else {
      onEnded(reply.value.stopped ? endedLine(task, remaining_s) : "No session is running.");
      setEnding(false);
      setReason("");
    }
    onDone();
  };

  return (
    <section aria-label="Session">
      <h2>Session</h2>
      <div>Task: {session.task}</div>
      <div>
        Time left: {countdown(session.remaining_s)}, until {clock(session.ends_at)}
      </div>
      <div>{overridesLine(session.overrides_left, session.overrides_max)}</div>
      {quiet === null ? null : <div>{stalledLine(quiet)}</div>}
      {breaksLeftLine(session) === null ? null : <div>{breaksLeftLine(session)}</div>}
      {pausedLine(session) === null ? null : <div>{pausedLine(session)}</div>}
      {ending ? (
        <form onSubmit={(event) => void end(event)}>
          <p>
            <label>
              Why are you ending early? (optional){" "}
              <input
                type="text"
                size={50}
                maxLength={500}
                value={reason}
                autoFocus
                onChange={(event) => setReason(event.target.value)}
              />
            </label>{" "}
            <button type="submit" disabled={busy}>
              End session
            </button>{" "}
            <button type="button" disabled={busy} onClick={() => setEnding(false)}>
              Cancel
            </button>
          </p>
        </form>
      ) : (
        <p>
          <PauseControls session={session} onNote={onEnded} onDone={onDone} />{" "}
          <button type="button" onClick={() => setEnding(true)}>
            End session
          </button>
        </p>
      )}
    </section>
  );
}
