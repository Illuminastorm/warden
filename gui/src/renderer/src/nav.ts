export const TAB_IDS = ["status", "start", "override", "summary", "explain", "labels"] as const;

export type TabId = (typeof TAB_IDS)[number];

/**
 * What every screen gets. `arg` is what another screen passed with `go`: the Override tab
 * gets a blocked key ("app-steam.scope"), Explain gets a local time ("2026-12-03 10:04:31").
 */
export interface ScreenProps {
  arg: string | null;
  go: (tab: TabId, arg?: string) => void;
}

export function isTabId(value: string): value is TabId {
  return (TAB_IDS as readonly string[]).includes(value);
}
