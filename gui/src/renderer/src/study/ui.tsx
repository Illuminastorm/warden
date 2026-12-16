import type { CSSProperties, ReactNode } from "react";
import type { Ink, Subject } from "./store";

/** The subject with this id, or null (no subject, or one since removed). */
export function subjectOf(subjects: Subject[], id: string | null): Subject | null {
  return id === null ? null : (subjects.find((s) => s.id === id) ?? null);
}

/**
 * A highlighter stroke behind `children`, covering `fraction` (0..1) of the row: the
 * notebook's one data mark. Without `fraction` it covers the text only.
 */
export function Stroke({
  ink,
  fraction,
  children,
}: {
  ink: Ink | "none";
  fraction?: number;
  children: ReactNode;
}) {
  const style =
    fraction === undefined
      ? undefined
      : ({ "--f": `${Math.max(0, Math.min(1, fraction)) * 100}%` } as CSSProperties);
  return (
    <span
      className={fraction === undefined ? "stroke" : "stroke stroke-row"}
      data-ink={ink}
      style={style}
    >
      <span className="stroke-text">{children}</span>
    </span>
  );
}

/** A subject's name, highlighted in its colour; "No subject" in plain ink. */
export function SubjectName({ subject }: { subject: Subject | null }) {
  if (subject === null) return <span className="quiet">No subject</span>;
  return <Stroke ink={subject.ink}>{subject.name}</Stroke>;
}

/** A select of the subjects, "No subject" first; the value is a subject id or "". */
export function SubjectSelect({
  subjects,
  value,
  onChange,
  disabled,
  label = "Subject",
}: {
  subjects: Subject[];
  value: string;
  onChange: (id: string) => void;
  disabled?: boolean;
  label?: string;
}) {
  return (
    <label className="field">
      <span className="field-label">{label}</span>
      <select value={value} disabled={disabled} onChange={(event) => onChange(event.target.value)}>
        <option value="">No subject</option>
        {subjects.map((s) => (
          <option key={s.id} value={s.id}>
            {s.name}
          </option>
        ))}
      </select>
    </label>
  );
}

/** "1 h 35", "50 min", "0 min": study time, short. */
export function hours(seconds: number): string {
  const minutes = Math.floor(seconds / 60);
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${String(minutes % 60).padStart(2, "0")}`;
}
