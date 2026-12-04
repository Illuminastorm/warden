import { useCallback, useEffect, useRef, useState } from "react";
import type { Candidate, Label, ProfileLists } from "../../../shared/api";
import { useApi } from "../api";
import { appFacts, clean, quoted, TEXT_CHARS, triggerName } from "../history/text";
import type { ScreenProps } from "../nav";

type Choice = Label | null;

const CHOICES: { value: string; text: string; label: Choice }[] = [
  { value: "on", text: "On", label: "on" },
  { value: "off", text: "Off", label: "off" },
  { value: "none", text: "Not labelled", label: null },
];
const KEYS: Record<string, Choice> = { o: "on", f: "off", u: null };
const LISTS: { name: keyof ProfileLists; text: string }[] = [
  { name: "allowed_apps", text: "Allowed apps" },
  { name: "allowed_domains", text: "Allowed sites" },
  { name: "keywords", text: "Keywords" },
  { name: "forbidden", text: "Forbidden" },
];

function valueOf(label: Choice): string {
  return label ?? "none";
}

/** True when a key press belongs to a text box, not to the case list. */
function typing(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  if (target.isContentEditable) return true;
  if (target instanceof HTMLTextAreaElement || target instanceof HTMLSelectElement) return true;
  return (
    target instanceof HTMLInputElement &&
    !["radio", "checkbox", "button", "submit"].includes(target.type)
  );
}

/**
 * Label judge cases by clicking: `evals/candidates.jsonl`, written by `warden-eval
 * candidates`. Each label runs `warden-eval label`, one at a time (each rewrites the
 * file), and "Move labelled cases" runs `warden-eval accept`.
 */
export function LabelsScreen(_props: ScreenProps) {
  const api = useApi();
  const [cases, setCases] = useState<Candidate[] | null>(null);
  const [wanted, setWanted] = useState<Record<string, Choice>>({}); // asked for, not yet saved
  const [selected, setSelected] = useState<string | null>(null);
  const [error, setError] = useState<string | null>(null);
  const [moved, setMoved] = useState<string | null>(null);
  const [accepting, setAccepting] = useState(false);
  const queue = useRef<Promise<void>>(Promise.resolve());
  const rows = useRef(new Map<string, HTMLTableRowElement>());

  const reload = useCallback(async () => {
    const r = await api.candidates();
    if (r.ok) {
      setCases(r.value);
      setWanted({});
    } else {
      setError(r.error);
    }
  }, [api]);

  useEffect(() => {
    void reload();
  }, [reload]);

  /** Runs `job` after every call asked for before it: one `warden-eval` at a time. */
  const enqueue = (job: () => Promise<void>) => {
    queue.current = queue.current.then(job).catch((e: unknown) => setError(String(e)));
  };

  const shownLabel = (c: Candidate): Choice => (c.id in wanted ? (wanted[c.id] ?? null) : c.label);

  const request = (c: Candidate, label: Choice) => {
    if (accepting || shownLabel(c) === label) return;
    setError(null);
    setMoved(null);
    setWanted((w) => ({ ...w, [c.id]: label }));
    enqueue(async () => {
      const r = await api.label(c.id, label);
      if (r.ok) {
        setCases((all) => all?.map((x) => (x.id === c.id ? { ...x, label } : x)) ?? all);
      } else {
        setError(r.error);
      }
      setWanted((w) => {
        if (!(c.id in w) || w[c.id] !== label) return w; // a later choice is still queued
        const rest = { ...w };
        delete rest[c.id];
        return rest;
      });
    });
  };

  const accept = () => {
    setError(null);
    setMoved(null);
    setAccepting(true);
    enqueue(async () => {
      const r = await api.acceptLabels();
      if (r.ok) {
        const { moved: n, left } = r.value;
        setMoved(
          `Moved ${n} labelled case${n === 1 ? "" : "s"} into judge.jsonl; ${left} still to label.`,
        );
        await reload();
      } else {
        setError(r.error);
      }
      setAccepting(false);
    });
  };

  /** Focuses a case's radio button for `label`, or its checked one. */
  const focusCase = (id: string, label?: Choice) => {
    const row = rows.current.get(id);
    const input =
      row?.querySelector<HTMLInputElement>(
        label === undefined ? "input:checked" : `input[value="${valueOf(label)}"]`,
      ) ?? row?.querySelector<HTMLInputElement>("input");
    input?.focus();
    setSelected(id);
  };

  useEffect(() => {
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey || e.metaKey || e.altKey || !cases?.length || typing(e.target)) return;
      const at = selected === null ? -1 : cases.findIndex((c) => c.id === selected);
      const move =
        e.key === "j" || e.key === "ArrowDown" ? 1 : e.key === "k" || e.key === "ArrowUp" ? -1 : 0;
      if (move !== 0) {
        e.preventDefault();
        const next = cases[at < 0 ? 0 : Math.min(cases.length - 1, Math.max(0, at + move))];
        if (next) focusCase(next.id);
        return;
      }
      const c = cases[at];
      if (c && e.key in KEYS) {
        e.preventDefault();
        const label = KEYS[e.key] ?? null;
        request(c, label);
        focusCase(c.id, label);
      }
    };
    document.addEventListener("keydown", onKey);
    return () => document.removeEventListener("keydown", onKey);
  });

  const labelled = cases?.filter((c) => shownLabel(c) !== null).length ?? 0;
  const left = (cases?.length ?? 0) - labelled;

  return (
    <>
      {error !== null && <p role="alert">{error}</p>}
      {moved !== null && <p role="status">{moved}</p>}
      {cases !== null && cases.length === 0 && (
        <p>No cases to label. Run warden-eval candidates to make them from your sessions.</p>
      )}
      {cases !== null && cases.length > 0 && (
        <>
          <p>
            {labelled} labelled, {left} left.{" "}
            <button type="button" disabled={accepting} onClick={accept}>
              Move labelled cases to judge.jsonl
            </button>
          </p>
          <p>Keys: j and k (or the arrows) move between cases; o on, f off, u not labelled.</p>
          <table>
            <thead>
              <tr>
                <th>Task</th>
                <th>App or site</th>
                <th>Details</th>
                <th>Trigger</th>
                <th>Source</th>
                <th>Label</th>
              </tr>
            </thead>
            <tbody>
              {cases.map((c, i) => (
                <tr
                  key={c.id}
                  ref={(row) => {
                    if (row) rows.current.set(c.id, row);
                    else rows.current.delete(c.id);
                  }}
                  aria-current={selected === c.id ? "true" : undefined}
                  onFocus={() => setSelected(c.id)}
                >
                  <td>
                    {clean(c.task, TEXT_CHARS)}
                    {c.minutes !== undefined && `, ${c.minutes} min`}
                    <Profile lists={c.profile ?? null} />
                  </td>
                  <td>{where(c)}</td>
                  <td>
                    <Details c={c} />
                  </td>
                  <td>{triggerName(c.trigger, !c.app)}</td>
                  <td>
                    {clean(c.source)}
                    {c.note && <div>Note: {clean(c.note, TEXT_CHARS)}</div>}
                  </td>
                  <td>
                    <span role="radiogroup" aria-label={`Label of ${c.id}`}>
                      {CHOICES.map((choice) => (
                        <label key={choice.value}>
                          <input
                            type="radio"
                            name={`case-${i}`}
                            value={choice.value}
                            checked={shownLabel(c) === choice.label}
                            onChange={() => request(c, choice.label)}
                          />
                          {choice.text}{" "}
                        </label>
                      ))}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </>
      )}
    </>
  );
}

/** The app's name, or the site's domain and path. */
function where(c: Candidate): string {
  if (c.app) return clean(c.app.name);
  if (!c.tab) return "";
  const path = c.tab.path && c.tab.path !== "/" ? c.tab.path : "";
  return clean(`${c.tab.domain}${path}`, TEXT_CHARS);
}

/** What the judge sees besides the name: the window's or tab's title, and an app's facts. */
function Details({ c }: { c: Candidate }) {
  const title = c.app ? c.app.title : c.tab?.title;
  const facts = c.app ? appFacts(c.app) : "";
  return (
    <>
      {title ? <div>{`${c.app ? "window" : "tab"} ${quoted(title)}`}</div> : null}
      {facts ? <div>{facts}</div> : null}
    </>
  );
}

/** The task profile the case's session had, when it had one. */
function Profile({ lists }: { lists: ProfileLists | null }) {
  const kept = LISTS.filter((l) => (lists?.[l.name] ?? []).length > 0);
  if (lists === null || kept.length === 0) return null;
  return (
    <details>
      <summary>Profile</summary>
      {kept.map((l) => (
        <div key={l.name}>
          {l.text}: {lists[l.name].map((entry) => clean(entry)).join(", ")}
        </div>
      ))}
    </details>
  );
}
