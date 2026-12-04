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
  return (
    <table>
      <thead>
        <tr>
          <th scope="col">App</th>
          <th scope="col">Focused</th>
          <th scope="col">Verdict</th>
          <th scope="col">Source</th>
          <th scope="col">Reason</th>
          <th scope="col">Off-task since</th>
          <th scope="col">Strikes</th>
          <th scope="col">Rung</th>
          <th scope="col">Frozen</th>
          <th scope="col">Pass until</th>
          <th scope="col"></th>
        </tr>
      </thead>
      <tbody>
        {sortApps(apps, blocked).map((app) => (
          <tr key={app.key}>
            <td>{app.name}</td>
            <td>{app.focused ? "yes" : ""}</td>
            <td>{app.verdict ?? "not judged"}</td>
            <td>{app.source ?? ""}</td>
            <td>{app.reason ?? ""}</td>
            <td>{app.offtask_since === null ? "" : clock(app.offtask_since)}</td>
            <td>{app.strikes > 0 ? app.strikes : ""}</td>
            <td>{app.rung ?? ""}</td>
            <td>{app.frozen ? (dryRun ? "would be" : "yes") : ""}</td>
            <td>{app.pass_until === null ? "" : clock(app.pass_until)}</td>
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
