import type { Entry, WakeInfo } from "../../../shared/api";
import { clockSeconds } from "../format";
import {
  appText,
  argsText,
  clean,
  entryText,
  kindText,
  RESULT_CHARS,
  wakeOutcome,
  wakeText,
} from "./text";

/** A trigger's wake: a `<details>` with its tool calls, latency and outcome. */
export function WakeDetails({ wake }: { wake: WakeInfo }) {
  const outcome = wakeOutcome(wake);
  return (
    <details>
      <summary>{wakeText(wake)}</summary>
      {wake.calls.length > 0 && (
        <table>
          <thead>
            <tr>
              <th>#</th>
              <th>Tool</th>
              <th>Arguments</th>
              <th>Result</th>
            </tr>
          </thead>
          <tbody>
            {wake.calls.map((call, i) => (
              <tr key={i}>
                <td>{i + 1}</td>
                <td>{clean(call.name, 30)}</td>
                <td>{argsText(call)}</td>
                <td>{clean(call.result, RESULT_CHARS)}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
      {outcome !== null && <p>{outcome}</p>}
    </details>
  );
}

/** What happened: the entry's line, and a trigger's wake under it. */
export function EntryWhat({ entry }: { entry: Entry }) {
  const wake = entry.kind === "trigger" ? entry.wake : null;
  return (
    <>
      {entryText(entry)}
      {wake && <WakeDetails wake={wake} />}
    </>
  );
}

/** The entries in a window, in time order: time, kind, app and what happened. */
export function EntryTable({ entries }: { entries: Entry[] }) {
  return (
    <table>
      <thead>
        <tr>
          <th>Time</th>
          <th>Kind</th>
          <th>App</th>
          <th>What happened</th>
        </tr>
      </thead>
      <tbody>
        {entries.map((entry, i) => (
          <tr key={i}>
            <td>{clockSeconds(entry.ts)}</td>
            <td>{kindText(entry)}</td>
            <td>{appText(entry)}</td>
            <td>
              <EntryWhat entry={entry} />
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
