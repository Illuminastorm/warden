# Warden's window

Warden's window is a study notebook: Electron, React and TypeScript. Today starts a study
session (with Warden, or on your own), Tracker shows time per subject, the streak and the
daily goal, Tasks keeps assignments, and Sessions plus the Warden tabs (Status, Override,
Explain, Labels) show Warden itself. Subjects, tasks, the goal and the study log are kept by
the daemon (`notebook.db`); the window keeps a copy in localStorage and a queue of changes, so
it works while the daemon is down. It is only a client: it talks to the daemon's control
socket and runs `warden` / `warden-eval`, and never acts on an app itself. The look:
`../DESIGN.md`; who it is for: `../PRODUCT.md`.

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
  With `WARDEN_GUI_FAKE=answers.json` the window uses a throwaway profile, and
  `WARDEN_GUI_STUDY=study.json` fills its notebook first.
