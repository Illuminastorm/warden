import type { ReactNode } from "react";
import type { AppRow } from "../../../shared/api";
import { clock } from "../format";

/** Blocked apps first, then off-task ones, then the rest, each in the daemon's order. */
export function sortApps(apps: AppRow[], blocked: ReadonlySet<string>): AppRow[] {
  const rank = (a: AppRow): number =>
    blocked.has(a.key) ? 0 : a.verdict === "off" || a.offtask_since !== null ? 1 : 2;
  return [...apps].sort((a, b) => rank(a) - rank(b));
}

/**
 * The app table: what Warden sees and what it made of each app. A blocked app has
 * "Ask for a pass". In a dry run nothing was frozen, so a frozen app "would be".
 */
export function AppTable({
  apps,
  blocked,
  dryRun,
  onAsk,
}: {
  apps: AppRow[];
  blocked: ReadonlySet<string>;
  dryRun: boolean;
  onAsk: (key: string) => void;
}) {
  if (apps.length === 0) return <p>No apps sensed yet.</p>;
  const rows = sortApps(apps, blocked);
  // A column every row leaves empty is left out, so the table fits the window.
  const columns: { head: string; cell: (app: AppRow) => ReactNode; always?: boolean }[] = [
    { head: "App", cell: (app) => app.name, always: true },
    { head: "Focused", cell: (app) => (app.focused ? "yes" : "") },
    { head: "Verdict", cell: (app) => app.verdict ?? "not judged", always: true },
    { head: "Source", cell: (app) => app.source ?? "" },
    { head: "Reason", cell: (app) => app.reason ?? "", always: true },
    {
      head: "Off-task since",
      cell: (app) => (app.offtask_since === null ? "" : clock(app.offtask_since)),
    },
    { head: "Strikes", cell: (app) => (app.strikes > 0 ? app.strikes : "") },
    { head: "Rung", cell: (app) => app.rung ?? "" },
    { head: "Frozen", cell: (app) => (app.frozen ? (dryRun ? "would be" : "yes") : "") },
    {
      head: "Pass until",
      cell: (app) => (app.pass_until === null ? "" : clock(app.pass_until)),
    },
  ];
  const shown = columns.filter((c) => c.always || rows.some((app) => c.cell(app) !== ""));
  return (
    <table className="apps">
      <thead>
        <tr>
          {shown.map((c) => (
            <th key={c.head} scope="col">
              {c.head}
            </th>
          ))}
          <th scope="col"></th>
        </tr>
      </thead>
      <tbody>
        {rows.map((app) => (
          <tr key={app.key}>
            {shown.map((c) => (
              <td key={c.head}>{c.cell(app)}</td>
            ))}
            {/* Plain layout: a button split over two lines reads as two. */}
            <td style={{ whiteSpace: "nowrap" }}>
              {blocked.has(app.key) ? (
                <button type="button" onClick={() => onAsk(app.key)}>
                  Ask for a pass
                </button>
              ) : null}
            </td>
          </tr>
        ))}
      </tbody>
    </table>
  );
}
