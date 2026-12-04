import { useState, type FormEvent } from "react";
import type { ProfileLists } from "../../../shared/api";

export type ListName = keyof ProfileLists;

/** One entry of a list, and whether the user keeps it. */
export interface Entry {
  text: string;
  keep: boolean;
}

export type EditableLists = Record<ListName, Entry[]>;

export const LISTS: { field: ListName; label: string }[] = [
  { field: "allowed_apps", label: "Allowed apps" },
  { field: "allowed_domains", label: "Allowed sites" },
  { field: "keywords", label: "Keywords" },
  { field: "forbidden", label: "Forbidden" },
];

/** A compiled profile's lists, every entry kept. */
export function editable(lists: ProfileLists): EditableLists {
  const entries = (items: string[]): Entry[] => items.map((text) => ({ text, keep: true }));
  return {
    allowed_apps: entries(lists.allowed_apps),
    allowed_domains: entries(lists.allowed_domains),
    keywords: entries(lists.keywords),
    forbidden: entries(lists.forbidden),
  };
}

/** The entries the user kept, as `start` takes them. */
export function kept(lists: EditableLists): ProfileLists {
  const texts = (entries: Entry[]): string[] => entries.filter((e) => e.keep).map((e) => e.text);
  return {
    allowed_apps: texts(lists.allowed_apps),
    allowed_domains: texts(lists.allowed_domains),
    keywords: texts(lists.keywords),
    forbidden: texts(lists.forbidden),
  };
}

/**
 * The four lists of a task profile: a checkbox per entry to keep it, and a box per list to
 * add one. The daemon normalizes what it gets (lowercase names, bare domains), so the
 * entries are sent as typed.
 */
export function ProfileEditor({
  lists,
  onChange,
  disabled,
}: {
  lists: EditableLists;
  onChange: (lists: EditableLists) => void;
  disabled: boolean;
}) {
  return (
    <>
      {LISTS.map(({ field, label }) => (
        <List
          key={field}
          label={label}
          entries={lists[field]}
          disabled={disabled}
          onChange={(entries) => onChange({ ...lists, [field]: entries })}
        />
      ))}
    </>
  );
}

function List({
  label,
  entries,
  disabled,
  onChange,
}: {
  label: string;
  entries: Entry[];
  disabled: boolean;
  onChange: (entries: Entry[]) => void;
}) {
  const [adding, setAdding] = useState("");

  const add = (event: FormEvent) => {
    event.preventDefault();
    const text = adding.trim();
    if (text === "") return;
    setAdding("");
    const at = entries.findIndex((e) => e.text === text);
    if (at >= 0) {
      onChange(entries.map((e, i) => (i === at ? { ...e, keep: true } : e)));
    } else {
      onChange([...entries, { text, keep: true }]);
    }
  };

  return (
    <fieldset>
      <legend>{label}</legend>
      {entries.length === 0 ? <div>None</div> : null}
      {entries.map((entry, i) => (
        <div key={entry.text}>
          <label>
            <input
              type="checkbox"
              checked={entry.keep}
              disabled={disabled}
              onChange={(event) =>
                onChange(
                  entries.map((e, j) => (j === i ? { ...e, keep: event.target.checked } : e)),
                )
              }
            />{" "}
            {entry.text}
          </label>
        </div>
      ))}
      <form onSubmit={add}>
        <input
          type="text"
          aria-label={`Add to ${label.toLowerCase()}`}
          maxLength={200}
          value={adding}
          disabled={disabled}
          onChange={(event) => setAdding(event.target.value)}
        />{" "}
        <button type="submit" disabled={disabled}>
          Add
        </button>
      </form>
    </fieldset>
  );
}
