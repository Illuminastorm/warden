import { useCallback, useEffect, useRef, useState } from "react";
import type { Result } from "../../shared/api";

/**
 * Calls `fetch` now and every `everyMs` while the screen is shown, never two at once.
 * `result` is null until the first answer. `refresh()` asks again at once (after an action).
 */
export function usePolled<T>(
  fetch: () => Promise<Result<T>>,
  everyMs: number,
): { result: Result<T> | null; refresh: () => void } {
  const [result, setResult] = useState<Result<T> | null>(null);
  const fetchRef = useRef(fetch);
  fetchRef.current = fetch;
  const busy = useRef(false);
  const live = useRef(true);

  const refresh = useCallback(() => {
    if (busy.current) return;
    busy.current = true;
    void fetchRef.current().then(
      (r) => {
        busy.current = false;
        if (live.current) setResult(r);
      },
      (e: unknown) => {
        busy.current = false;
        if (live.current) setResult({ ok: false, error: String(e), notRunning: false });
      },
    );
  }, []);

  useEffect(() => {
    live.current = true;
    refresh();
    const timer = setInterval(refresh, everyMs);
    return () => {
      live.current = false;
      clearInterval(timer);
    };
  }, [refresh, everyMs]);

  return { result, refresh };
}
