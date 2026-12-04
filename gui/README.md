# Warden's window

A bare-bones desktop window for Warden: Electron, React and TypeScript, black and white.
It is only a client: it talks to the daemon's control socket and runs `warden` /
`warden-eval`, and never acts on an app itself. The look comes later.

```sh
cd gui
npm ci            # once; Electron fetches its binary on first run (~/.cache/electron)
npm run build
npm start         # the window, on the running daemon (systemctl --user start warden)
npm run check     # format check, types, tests (no display needed)
```

- `src/shared/api.ts`: the contract between the screens, the bridge and Warden.
- `src/main/`: the bridge (Electron's main process). `src/preload/`: `window.warden`.
- `src/renderer/`: the screens.
- `scripts/test-daemon.sh` and `scripts/screenshot.sh`: a private daemon and pictures of
  a tab from a hidden display, for checks that must not touch the real desktop or daemon.
