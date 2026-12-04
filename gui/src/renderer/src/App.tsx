import { useEffect, useState, type ComponentType } from "react";
import { isTabId, type ScreenProps, type TabId } from "./nav";
import { ExplainScreen } from "./screens/Explain";
import { LabelsScreen } from "./screens/Labels";
import { OverrideScreen } from "./screens/Override";
import { StartScreen } from "./screens/Start";
import { StatusScreen } from "./screens/Status";
import { SummaryScreen } from "./screens/Summary";

const TABS: { id: TabId; label: string; Screen: ComponentType<ScreenProps> }[] = [
  { id: "status", label: "Status", Screen: StatusScreen },
  { id: "start", label: "Start", Screen: StartScreen },
  { id: "override", label: "Override", Screen: OverrideScreen },
  { id: "summary", label: "Summary", Screen: SummaryScreen },
  { id: "explain", label: "Explain", Screen: ExplainScreen },
  { id: "labels", label: "Labels", Screen: LabelsScreen },
];

function tabFromHash(): TabId {
  const hash = window.location.hash.slice(1);
  return isTabId(hash) ? hash : "status";
}

export function App() {
  const [tab, setTab] = useState<TabId>(tabFromHash);
  const [arg, setArg] = useState<string | null>(null);

  useEffect(() => {
    window.history.replaceState(null, "", `#${tab}`);
  }, [tab]);

  const go = (next: TabId, nextArg?: string) => {
    setArg(nextArg ?? null);
    setTab(next);
  };
  const current = TABS.find((t) => t.id === tab) ?? TABS[0]!;

  return (
    <>
      <nav>
        {TABS.map((t) => (
          <button
            key={t.id}
            type="button"
            aria-current={t.id === tab ? "page" : undefined}
            onClick={() => go(t.id)}
          >
            {t.label}
          </button>
        ))}
      </nav>
      <main>
        <current.Screen key={`${current.id}:${arg ?? ""}`} arg={arg} go={go} />
      </main>
    </>
  );
}
