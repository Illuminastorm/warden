/**
 * Canned answers instead of the bridge, for pictures of a screen without a daemon:
 * WARDEN_GUI_FAKE=answers.json, where the file maps a WardenApi method to the Result it
 * returns, e.g. {"status": {"ok": true, "value": {...}}}. A method it doesn't name answers
 * "not in the fake answers". Never used unless that variable is set.
 */
import { readFileSync } from "node:fs";
import { ipcMain } from "electron";
import { channel, METHODS, type Result } from "../shared/api";

export function registerFake(file: string): void {
  const answers = JSON.parse(readFileSync(file, "utf-8")) as Record<string, Result<unknown>>;
  for (const method of METHODS) {
    const answer: Result<unknown> = answers[method] ?? {
      ok: false,
      error: `${method} is not in the fake answers`,
      notRunning: false,
    };
    ipcMain.handle(channel(method), () => answer);
  }
}
