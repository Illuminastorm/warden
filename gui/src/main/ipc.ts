/**
 * The bridge's handlers: one `ipcMain.handle` per WardenApi method (src/shared/api.ts).
 * Chunk 19 builds them; until then every method answers "not built yet".
 */
import { ipcMain } from "electron";
import { channel, METHODS, type Result } from "../shared/api";

export function registerBridge(): void {
  for (const method of METHODS) {
    ipcMain.handle(channel(method), (): Result<never> => ({
      ok: false,
      error: "not built yet",
      notRunning: false,
    }));
  }
}
