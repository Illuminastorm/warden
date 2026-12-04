/** Plain text for times and durations, shared by every screen. Times are Unix seconds. */

const pad = (n: number): string => String(n).padStart(2, "0");

/** Local wall-clock time, "14:05". */
export function clock(ts: number): string {
  const d = new Date(ts * 1000);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}`;
}

/** Local wall-clock time with seconds, "14:05:09". */
export function clockSeconds(ts: number): string {
  const d = new Date(ts * 1000);
  return `${clock(ts)}:${pad(d.getSeconds())}`;
}

/** Local date, "2026-12-04". */
export function day(ts: number): string {
  const d = new Date(ts * 1000);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}

/** A length of time: "40 s", "12 min", "1 h 05 min". */
export function duration(seconds: number): string {
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s} s`;
  const minutes = Math.floor(s / 60);
  if (minutes < 60) return `${minutes} min`;
  return `${Math.floor(minutes / 60)} h ${pad(minutes % 60)} min`;
}

/** Time left on a countdown: "4:07", "1:02:07". */
export function countdown(seconds: number): string {
  const s = Math.max(0, Math.floor(seconds));
  const h = Math.floor(s / 3600);
  const m = Math.floor((s % 3600) / 60);
  const rest = pad(s % 60);
  return h > 0 ? `${h}:${pad(m)}:${rest}` : `${m}:${rest}`;
}
