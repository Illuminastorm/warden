import { useState, type FormEvent } from "react";
import { day } from "../format";
import type { ScreenProps } from "../nav";
import {
  dueGroup,
  dueLabel,
  newId,
  updateStudy,
  useStudy,
  type DueGroup,
  type Task,
} from "../study/store";
import { SubjectName, SubjectSelect, subjectOf } from "../study/ui";

const GROUPS: { group: DueGroup; title: string }[] = [
  { group: "overdue", title: "Overdue" },
  { group: "soon", title: "This week" },
  { group: "later", title: "Later" },
  { group: "undated", title: "No due date" },
];

/** Tasks and assignments: add one, tick it off, or start studying it. */
export function TasksScreen({ go }: ScreenProps) {
  const data = useStudy();
  const today = day(Date.now() / 1000);
  const [title, setTitle] = useState("");
  const [subjectId, setSubjectId] = useState("");
  const [due, setDue] = useState("");

  const add = (event: FormEvent) => {
    event.preventDefault();
    const text = title.trim();
    if (text === "") return;
    updateStudy((d) => ({
      ...d,
      tasks: [
        ...d.tasks,
        { id: newId(), title: text, subjectId: subjectId || null, due: due || null, done: false },
      ],
    }));
    setTitle("");
    setDue("");
  };

  const change = (id: string, patch: Partial<Task>) =>
    updateStudy((d) => ({
      ...d,
      tasks: d.tasks.map((t) => (t.id === id ? { ...t, ...patch } : t)),
    }));
  const remove = (id: string) =>
    updateStudy((d) => ({ ...d, tasks: d.tasks.filter((t) => t.id !== id) }));

  const sorted = [...data.tasks].sort((a, b) => (a.due ?? "9999").localeCompare(b.due ?? "9999"));
  const done = sorted.filter((t) => t.done);

  const row = (t: Task) => (
    <li key={t.id} className={t.done ? "done" : undefined}>
      <label className="check">
        <input
          type="checkbox"
          checked={t.done}
          onChange={(e) => change(t.id, { done: e.target.checked })}
        />
        <span className="task-title">{t.title}</span>
      </label>
      <SubjectName subject={subjectOf(data.subjects, t.subjectId)} />
      <span className={t.due !== null && t.due < today && !t.done ? "due late" : "due"}>
        {t.due === null ? "" : dueLabel(t.due, today)}
      </span>
      <span className="row-actions">
        {t.done ? null : (
          <button type="button" className="link" onClick={() => go("today", t.id)}>
            Study this
          </button>
        )}
        <button
          type="button"
          className="link quiet-link"
          aria-label={`Delete ${t.title}`}
          onClick={() => remove(t.id)}
        >
          Delete
        </button>
      </span>
    </li>
  );

  return (
    <>
      <header className="page-head">
        <h1>Tasks</h1>
      </header>
      <form className="add-row" onSubmit={add}>
        <label className="field grow">
          <span className="field-label">New task or assignment</span>
          <input
            type="text"
            maxLength={200}
            placeholder="Read chapter 4"
            value={title}
            onChange={(e) => setTitle(e.target.value)}
          />
        </label>
        <SubjectSelect subjects={data.subjects} value={subjectId} onChange={setSubjectId} />
        <label className="field">
          <span className="field-label">Due</span>
          <input type="date" value={due} onChange={(e) => setDue(e.target.value)} />
        </label>
        <button type="submit" className="primary">
          Add
        </button>
      </form>

      {data.tasks.length === 0 ? (
        <p className="empty">
          No tasks yet. Write down what's due, and it shows up on Today with a day to go.
        </p>
      ) : null}

      {GROUPS.map(({ group, title: heading }) => {
        const tasks = sorted.filter((t) => dueGroup(t, today) === group);
        if (tasks.length === 0) return null;
        return (
          <section key={group} aria-label={heading}>
            <h2>{heading}</h2>
            <ul className="task-list">{tasks.map(row)}</ul>
          </section>
        );
      })}

      {done.length === 0 ? null : (
        <details className="done-list">
          <summary>Done ({done.length})</summary>
          <ul className="task-list">{done.map(row)}</ul>
        </details>
      )}
    </>
  );
}
