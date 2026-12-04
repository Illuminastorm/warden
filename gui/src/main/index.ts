/**
 * Warden's window: Electron's main process.
 *
 * The window is only a client. It relays to the daemon's control socket and runs the
 * `warden` / `warden-eval` commands; it never acts on an app itself (AGENTS.md rules 1-2).
 * The renderer gets nothing but `window.warden` (src/shared/api.ts): no Node, no remote
 * content, no navigation, no new windows.
 *
 * For checks without a desktop: WARDEN_GUI_TAB=<tab> opens that tab,
 * WARDEN_GUI_SCREENSHOT=<file.png> saves the window to that file and quits
 * (after WARDEN_GUI_SCREENSHOT_DELAY_MS, default 2000), and WARDEN_GUI_FAKE=<answers.json>
 * replaces the bridge with canned answers (./fake.ts).
 */
import { writeFile } from "node:fs/promises";
import { join } from "node:path";
import { app, BrowserWindow, Menu } from "electron";
import { registerFake } from "./fake";
import { registerBridge } from "./ipc";

function createWindow(): BrowserWindow {
  const win = new BrowserWindow({
    width: 1100,
    height: 760,
    title: "Warden",
    show: false,
    webPreferences: {
      preload: join(__dirname, "../preload/index.js"),
      contextIsolation: true,
      sandbox: true,
      nodeIntegration: false,
      webSecurity: true,
    },
  });
  win.webContents.setWindowOpenHandler(() => ({ action: "deny" }));
  win.webContents.on("will-navigate", (event) => event.preventDefault());
  win.once("ready-to-show", () => win.show());

  const hash = process.env.WARDEN_GUI_TAB ?? "";
  const devUrl = process.env.ELECTRON_RENDERER_URL;
  if (!app.isPackaged && devUrl) {
    void win.loadURL(hash ? `${devUrl}#${hash}` : devUrl);
  } else {
    void win.loadFile(join(__dirname, "../renderer/index.html"), hash ? { hash } : {});
  }
  return win;
}

async function screenshot(win: BrowserWindow, file: string): Promise<void> {
  const delay = Number(process.env.WARDEN_GUI_SCREENSHOT_DELAY_MS ?? "2000");
  await new Promise((resolve) => setTimeout(resolve, delay));
  const image = await win.webContents.capturePage();
  await writeFile(file, image.toPNG());
  app.quit();
}

// Warden's judge settles "warden-window" on-task by rule (SHELL_APPS in
// src/warden/agent/profile.py): the window the user asks for a pass in is never judged,
// nudged or frozen. Under Electron's own name, "electron", it would be judged like any app.
process.title = "warden-window";
Menu.setApplicationMenu(null);
void app.whenReady().then(() => {
  const fake = process.env.WARDEN_GUI_FAKE;
  if (fake) registerFake(fake);
  else registerBridge();
  const win = createWindow();
  const file = process.env.WARDEN_GUI_SCREENSHOT;
  if (file) {
    win.webContents.once("did-finish-load", () => void screenshot(win, file));
  }
});
app.on("window-all-closed", () => app.quit());
