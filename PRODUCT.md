# Product

<!-- impeccable:product-schema 1 -->

## Platform

web

## Users

Students on a Linux desktop who want help staying focused while they study, not only the author: first-run and empty states matter. Warden must never feel like surveillance or nagging to them.

## Product Purpose

Warden helps users return to their declared task without acting unexpectedly. Its window is a study app: a notebook where a student keeps track of their studying and, when they choose, starts a focus session that Warden keeps.

## Positioning

Warden tracks running apps at process level. An LLM judges whether each app is relevant to the user's declared task, while a deterministic policy controls gradual escalation.

## Operating Context

Users declare a task and duration, then work across applications on a systemd-based Linux desktop. They can review status, request an override, or end a session. The Electron/React GUI is a client of the Warden daemon; it does not make enforcement decisions.

## Capabilities and Constraints

- The interface reports daemon status and apps, starts and ends sessions, supports overrides, and reads session history.
- Dry run is the default.
- Enforcement is limited to the user's own session; protected processes must remain untouched.
- If sensing, the model, or an adapter fails, Warden takes no action against the user.
- Window titles, process details, and URLs are untrusted; redact private data before model use.
- Linux/systemd desktop support is the product's current target.
- The study app's tracker covers study time per subject, streaks and a daily goal, Warden session history, and tasks and assignments. Session history comes from the daemon; subjects, the daily goal, streaks and tasks are kept by the daemon too (`notebook.db`, decided 2026-12-09), with a copy and a queue of changes in the window so it works while the daemon is down.
- A hidden dev suite (Ctrl+Shift+D and a password) runs test sessions with their own dry run, model and forced verdicts, rungs and passes. It is off during lessons (any real session), which always run on the config's settings.
- Starting a Warden session is an option inside the study app, not its only purpose; the existing start flow (task, minutes, optional model-compiled task profile) stays the way a session starts.

## Evidence on Hand

- `README.md` documents the product behavior, safety rules, and Linux setup.
- `docs/BUILD_PLAN.md` specifies the daemon, GUI, interfaces, and test expectations.
- `tests/` and `gui/src/` contain automated checks and implementation evidence.
- No customer testimonials, usage metrics, or external validation are established; do not invent them.

## Brand Commitments

- The study app's main theme is a cozy notebook (user's brief, 2026-12-09). This replaces the black-and-white "browser's own controls" look in `docs/BUILD_PLAN.md`.

## Product Principles

- Keep the user in control of sessions and overrides.
- Fail open rather than take enforcement action when a dependency fails.
- Keep enforcement deterministic and separate from model judgment.
- Minimize sensitive data exposed to models.
