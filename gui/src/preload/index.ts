/**
 * Exposes `window.warden` (WardenApi, src/shared/api.ts) to the renderer and nothing else.
 * Runs sandboxed: each method is one `ipcRenderer.invoke` on its channel.
 */
import { contextBridge, ipcRenderer } from "electron";
import { channel, METHODS, type WardenApi } from "../shared/api";

const api = Object.fromEntries(
  METHODS.map((method) => [
    method,
    (...args: unknown[]) => ipcRenderer.invoke(channel(method), ...args),
  ]),
) as unknown as WardenApi;

contextBridge.exposeInMainWorld("warden", api);
