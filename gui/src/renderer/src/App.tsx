import { useEffect, useState, type ComponentType } from "react";
import { useApi } from "./api";
import { DevSuite } from "./dev/DevSuite";
import { isTabId, type ScreenProps, type TabId } from "./nav";
import { ExplainScreen } from "./screens/Explain";
import { LabelsScreen } from "./screens/Labels";
import { OverrideScreen } from "./screens/Override";
import { StatusScreen } from "./screens/Status";
import { SummaryScreen } from "./screens/Summary";
import { TasksScreen } from "./screens/Tasks";
import { TodayScreen } from "./screens/Today";
import { TrackerScreen } from "./screens/Tracker";
import { linkStudy, syncStudy } from "./study/store";

/** How often the notebook is synced with the daemon (it also syncs after each change). */
const SYNC_EVERY_MS = 5000;

interface Tab {
  id: TabId;
  label: string;
  Screen: ComponentType<ScreenProps>;
  /** The page's heading, for screens that don't draw their own. */
  title?: string;
}

/** The notebook's own pages. */
const STUDY: Tab[] = [
  { id: "today", label: "Today", Screen: TodayScreen },
  { id: "tracker", label: "Tracker", Screen: TrackerScreen },
  { id: "tasks", label: "Tasks", Screen: TasksScreen },
  { id: "summary", label: "Sessions", Screen: SummaryScreen, title: "Warden sessions" },
];

/** Warden's own screens: what it sees, passes, why it acted, and labels. */
const WARDEN: Tab[] = [
  { id: "status", label: "Status", Screen: StatusScreen, title: "What Warden sees" },
  { id: "override", label: "Override", Screen: OverrideScreen, title: "Ask for a pass" },
  { id: "explain", label: "Explain", Screen: ExplainScreen, title: "Why Warden acted" },
  { id: "labels", label: "Labels", Screen: LabelsScreen, title: "Label Warden's calls" },
];

const TABS = [...STUDY, ...WARDEN];

function tabFromHash(): TabId {
  const hash = window.location.hash.slice(1);
  return isTabId(hash) ? hash : "today";
}

export function App() {
  const [tab, setTab] = useState<TabId>(tabFromHash);
  const [arg, setArg] = useState<string | null>(null);
  const api = useApi();
  const [dev, setDev] = useState(false);
  const [devToken, setDevToken] = useState<string | null>(null);

  useEffect(() => {
    linkStudy(api);
    const timer = setInterval(() => void syncStudy(), SYNC_EVERY_MS);
    return () => {
      clearInterval(timer);
      linkStudy(null);
    };
  }, [api]);

  useEffect(() => {
    // The dev suite's only way in: Ctrl+Shift+D (nothing on screen points at it).
    const onKey = (e: KeyboardEvent) => {
      if (e.ctrlKey && e.shiftKey && !e.altKey && e.key.toLowerCase() === "d") {
        e.preventDefault();
        setDev((open) => !open);
      }
    };
    window.addEventListener("keydown", onKey);
    return () => window.removeEventListener("keydown", onKey);
  }, []);

  useEffect(() => {
    window.history.replaceState(null, "", `#${tab}`);
  }, [tab]);

  const go = (next: TabId, nextArg?: string) => {
    setArg(nextArg ?? null);
    setTab(next);
  };
  const current = TABS.find((t) => t.id === tab) ?? TABS[0]!;

  const button = (t: Tab) => (
    <button
      key={t.id}
      type="button"
      className="tab"
      aria-current={t.id === tab ? "page" : undefined}
      onClick={() => go(t.id)}
    >
      <span className="tab-text">{t.label}</span>
    </button>
  );

  return (
    <div className="sheet">
      <nav aria-label="Pages">
        <span className="brand">Warden</span>
        <div className="tabs">{STUDY.map(button)}</div>
        <div className="tabs warden-tabs" role="group" aria-label="Warden">
          {WARDEN.map(button)}
        </div>
      </nav>
      <main>
        {current.title === undefined ? null : (
          <header className="page-head">
            <h1>{current.title}</h1>
          </header>
        )}
        <current.Screen key={`${current.id}:${arg ?? ""}`} arg={arg} go={go} />
      </main>
      {dev ? (
        <DevSuite token={devToken} setToken={setDevToken} onClose={() => setDev(false)} />
      ) : null}
    </div>
  );
}
