import { useCallback, useEffect, useRef, useState, type FormEvent } from "react";
import type { AppRow, DevModel, DevState, Result, Rung, VerdictValue } from "../../../shared/api";
import { useApi } from "../api";
import { Checks } from "./Checks";
import { countdown } from "../format";
import { usePolled } from "../hooks";
import { errorText } from "../session/words";

/**
 * The dev suite: Ctrl+Shift+D, then the password. Not a page: nothing in the window points
 * at it. The daemon decides everything here: it checks the password, hands out the token,
 * and refuses every dev command while a lesson (any session but a test session) runs, so
 * the window only shows what it was told.
 *
 * Its settings (dry run, the model) apply to test sessions only, which it starts itself;
 * the forcing tools (verdicts, rungs, passes) work only inside one.
 */
export function DevSuite({
  token,
  setToken,
  onClose,
}: {
  token: string | null;
  setToken: (token: string | null) => void;
  onClose: () => void;
}) {
  const api = useApi();
  const status = usePolled(() => api.status(), 2000);
  const live = status.result?.ok ? status.result.value : null;
  const lesson = live?.session != null && live.session.test !== true;
  const locked = useCallback(() => setToken(null), [setToken]);

  useEffect(() => {
    if (lesson && token !== null) setToken(null); // the daemon has revoked it already
  }, [lesson, token, setToken]);

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.key === "Escape") onClose();
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, [onClose]);

  let body;
  if (status.result === null) body = null;
  else if (!status.result.ok) body = <p className="note warn">{errorText(status.result)}</p>;
  else if (lesson) {
    body = (
      <>
        <p className="note" role="status">
          A lesson is running. The dev suite is off until it ends.
        </p>
        {live?.session && <Checks session={live.session} />}
      </>
    );
  } else if (token === null) body = <Unlock onUnlocked={setToken} />;
  else {
    body = (
      <Unlocked
        token={token}
        test={live?.session?.test === true ? live.session : null}
        onLocked={locked}
        onChange={status.refresh}
      />
    );
  }
  const checks = !lesson && token !== null && live?.session ? live.session : null;

  return (
    <div className="dev-backdrop" onClick={onClose}>
      <section
        className="dev-panel"
        role="dialog"
        aria-modal="true"
        aria-labelledby="dev-h"
        onClick={(e) => e.stopPropagation()}
      >
        <header className="dev-head">
          <h2 id="dev-h">Dev suite</h2>
          <button type="button" className="link" onClick={onClose}>
            Close
          </button>
        </header>
        {body}
        {checks && <Checks session={checks} />}
      </section>
    </div>
  );
}

function Unlock({ onUnlocked }: { onUnlocked: (token: string) => void }) {
  const api = useApi();
  const [password, setPassword] = useState("");
  const [error, setError] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);
  const input = useRef<HTMLInputElement>(null);
  useEffect(() => input.current?.focus(), []);

  const submit = async (e: FormEvent) => {
    e.preventDefault();
    setBusy(true);
    const reply = await api.devUnlock(password);
    setBusy(false);
    setPassword("");
    if (reply.ok) onUnlocked(reply.value.token);
    else setError(errorText(reply));
  };

  return (
    <form className="dev-unlock" onSubmit={(e) => void submit(e)}>
      <label className="field">
        <span>Password</span>
        <input
          ref={input}
          type="password"
          autoComplete="off"
          maxLength={200}
          value={password}
          onChange={(e) => setPassword(e.target.value)}
        />
      </label>
      <button type="submit" className="primary" disabled={busy || password === ""}>
        Unlock
      </button>
      {error === null ? null : (
        <p className="note warn" role="alert">
          {error}
        </p>
      )}
    </form>
  );
}

interface TestSession {
  task: string;
  remaining_s: number;
}

function Unlocked({
  token,
  test,
  onLocked,
  onChange,
}: {
  token: string;
  test: TestSession | null;
  onLocked: () => void;
  onChange: () => void;
}) {
  const api = useApi();
  const [dev, setDev] = useState<DevState | null>(null);
  const [note, setNote] = useState<{ text: string; bad: boolean } | null>(null);

  useEffect(() => {
    void api.devState(token).then((r) => {
      if (r.ok) setDev(r.value);
      else onLocked();
    });
  }, [api, token, onLocked]);

  /** Runs a dev command; keeps its state, or says why not (and locks on a lost token). */
  const run = async (what: string, call: Promise<Result<DevState>>) => {
    const reply = await call;
    if (reply.ok) {
      setDev(reply.value);
      setNote({ text: what, bad: false });
      onChange();
    } else {
      setNote({ text: errorText(reply), bad: true });
      if (/locked|lesson/.test(reply.error)) onLocked();
    }
  };

  const lock = async () => {
    await api.devLock(token);
    onLocked();
  };

  if (dev === null) return null;
  return (
    <div className="dev-body">
      {note === null ? null : (
        <p className={note.bad ? "note warn" : "note"} role={note.bad ? "alert" : "status"}>
          {note.text}
        </p>
      )}
      <Settings dev={dev} onSet={(what, s) => void run(what, api.devSet(token, s))} />
      {test === null ? (
        <StartTest
          onStart={(t, m) => void run("Test session started.", api.devStart(token, t, m))}
        />
      ) : (
        <Force
          token={token}
          test={test}
          run={(what, call) => void run(what, call)}
          onEnd={async () => {
            const reply = await api.end("ended in the dev suite");
            setNote(
              reply.ok
                ? { text: "Test session ended.", bad: false }
                : { text: errorText(reply), bad: true },
            );
            onChange();
          }}
        />
      )}
      <p className="dev-foot">
        <button type="button" onClick={() => void lock()}>
          Lock
        </button>
        <span className="quiet">Lessons always run on config.toml&apos;s settings.</span>
      </p>
    </div>
  );
}

const MODELS: [DevModel, string][] = [
  ["configured", "The configured model"],
  ["replay", "Replay cassettes (no network)"],
  ["none", "No model (rules and profile only)"],
];

function Settings({
  dev,
  onSet,
}: {
  dev: DevState;
  onSet: (what: string, settings: { dry_run?: boolean | null; model?: DevModel }) => void;
}) {
  const config = dev.config_dry_run ? "dry run" : "live";
  const dry: [boolean | null, string][] = [
    [null, `As config.toml (${config})`],
    [true, "Dry run: log only"],
    [false, "Live: really act"],
  ];
  return (
    <div className="dev-settings">
      <fieldset>
        <legend>Test sessions: dry run</legend>
        {dry.map(([value, label]) => (
          <div key={String(value)}>
            <label className="check">
              <input
                type="radio"
                name="dev-dry"
                checked={dev.dry_run === value}
                onChange={() => onSet(`Test sessions: ${label.toLowerCase()}.`, { dry_run: value })}
              />
              {label}
            </label>
          </div>
        ))}
        <p className="quiet">
          Now: {dev.effective_dry_run ? "dry run, nothing is acted on" : "live, Warden acts"}.
        </p>
      </fieldset>
      <fieldset>
        <legend>Test sessions: model</legend>
        {MODELS.map(([value, label]) => (
          <div key={value}>
            <label className="check">
              <input
                type="radio"
                name="dev-model"
                checked={dev.model === value}
                onChange={() =>
                  onSet(`Next test session's model: ${label.toLowerCase()}.`, { model: value })
                }
              />
              {label}
            </label>
          </div>
        ))}
        <p className="quiet">Takes effect at the next test session.</p>
      </fieldset>
    </div>
  );
}

function StartTest({ onStart }: { onStart: (task: string, minutes: number) => void }) {
  const [task, setTask] = useState("Try the ladder");
  const [minutes, setMinutes] = useState("10");
  const n = Number(minutes);
  const good = task.trim() !== "" && Number.isInteger(n) && n >= 1 && n <= 480;
  return (
    <form
      className="dev-start"
      onSubmit={(e) => {
        e.preventDefault();
        if (good) onStart(task.trim(), n);
      }}
    >
      <label className="field grow">
        <span>Test task</span>
        <input value={task} maxLength={180} onChange={(e) => setTask(e.target.value)} />
      </label>
      <label className="field minutes">
        <span>Minutes</span>
        <input inputMode="numeric" value={minutes} onChange={(e) => setMinutes(e.target.value)} />
      </label>
      <button type="submit" className="primary" disabled={!good}>
        Start test session
      </button>
    </form>
  );
}

const VERDICTS: VerdictValue[] = ["on", "off", "unsure"];
const RUNGS: Rung[] = ["notify", "warn", "freeze", "close"];

function Force({
  token,
  test,
  run,
  onEnd,
}: {
  token: string;
  test: TestSession;
  run: (what: string, call: Promise<Result<DevState>>) => void;
  onEnd: () => Promise<void>;
}) {
  const api = useApi();
  const apps = usePolled(() => api.apps(), 2000);
  const rows: AppRow[] = apps.result?.ok ? apps.result.value.apps : [];
  const [other, setOther] = useState("");

  const tools = (key: string, name: string) => (
    <ForceRow
      key={key}
      name={name}
      onVerdict={(v) => run(`${name}: ${v}.`, api.devVerdict(token, key, v))}
      onRung={(r) => run(`${name}: ${r} sent.`, api.devRung(token, key, r))}
      onPass={(m) => run(`${name}: a ${m}-minute pass.`, api.devPass(token, key, m))}
    />
  );

  return (
    <div className="dev-force">
      <p className="dev-test">
        <strong>Test session</strong> {test.task} · {countdown(test.remaining_s)} left{" "}
        <button type="button" onClick={() => void onEnd()}>
          End it
        </button>
      </p>
      <table>
        <thead>
          <tr>
            <th>App or site</th>
            <th>Now</th>
            <th>Verdict</th>
            <th>Rung</th>
            <th>Pass</th>
          </tr>
        </thead>
        <tbody>
          {rows.length === 0 ? (
            <tr>
              <td colSpan={5} className="quiet">
                Nothing sensed yet.
              </td>
            </tr>
          ) : (
            rows.map((row) => (
              <ForceRow
                key={row.key}
                name={row.name}
                now={[
                  row.verdict ?? "unjudged",
                  row.rung,
                  row.frozen ? "frozen" : null,
                  row.pass_until ? "pass" : null,
                ]
                  .filter(Boolean)
                  .join(" · ")}
                onVerdict={(v) => run(`${row.name}: ${v}.`, api.devVerdict(token, row.key, v))}
                onRung={(r) => run(`${row.name}: ${r} sent.`, api.devRung(token, row.key, r))}
                onPass={(m) =>
                  run(`${row.name}: a ${m}-minute pass.`, api.devPass(token, row.key, m))
                }
              />
            ))
          )}
          {other.trim() === "" ? null : tools(other.trim(), other.trim())}
        </tbody>
      </table>
      <label className="field">
        <span>Another app id or site</span>
        <input
          value={other}
          maxLength={200}
          placeholder="youtube.com"
          onChange={(e) => setOther(e.target.value)}
        />
      </label>
    </div>
  );
}

function ForceRow({
  name,
  now,
  onVerdict,
  onRung,
  onPass,
}: {
  name: string;
  now?: string;
  onVerdict: (v: VerdictValue) => void;
  onRung: (r: Rung) => void;
  onPass: (minutes: number) => void;
}) {
  const [rung, setRung] = useState<Rung>("notify");
  const [minutes, setMinutes] = useState("15");
  const n = Number(minutes);
  return (
    <tr>
      <td>{name}</td>
      <td className="quiet">{now ?? ""}</td>
      <td className="dev-buttons">
        {VERDICTS.map((v) => (
          <button key={v} type="button" onClick={() => onVerdict(v)} aria-label={`${name} ${v}`}>
            {v}
          </button>
        ))}
      </td>
      <td className="dev-buttons">
        <select
          value={rung}
          aria-label={`Rung for ${name}`}
          onChange={(e) => setRung(e.target.value as Rung)}
        >
          {RUNGS.map((r) => (
            <option key={r}>{r}</option>
          ))}
        </select>
        <button type="button" onClick={() => onRung(rung)} aria-label={`Send ${rung} to ${name}`}>
          Send
        </button>
      </td>
      <td className="dev-buttons">
        <input
          className="dev-minutes"
          inputMode="numeric"
          aria-label={`Pass minutes for ${name}`}
          value={minutes}
          onChange={(e) => setMinutes(e.target.value)}
        />
        <button
          type="button"
          disabled={!Number.isInteger(n) || n < 1 || n > 240}
          onClick={() => onPass(n)}
          aria-label={`Pass for ${name}`}
        >
          Pass
        </button>
      </td>
    </tr>
  );
}
