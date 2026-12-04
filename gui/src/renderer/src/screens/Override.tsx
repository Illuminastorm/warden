import { useEffect, useId, useRef, useState, type FormEvent } from "react";
import type {
  BlockedApp,
  OverrideOpened,
  OverrideReply,
  Result,
  SessionStatus,
  Status,
} from "../../../shared/api";
import { useApi } from "../api";
import { usePolled } from "../hooks";
import type { ScreenProps } from "../nav";
import {
  blockedText,
  endedLine,
  errorText,
  NOT_RUNNING,
  oneLine,
  overridesLine,
  passLine,
  withStop,
} from "../session/words";

interface Line {
  who: "you" | "warden" | "note";
  text: string;
}

interface Conversation {
  opened: OverrideOpened;
  lines: Line[];
  /** Nothing more to say: decided, out of turns, or failed. */
  over: boolean;
  /** Minutes of the pass the user may take now that the model failed; 0 when none. */
  fallback: number;
  /** The desk decided to end the session, for this reason: the user is asked first. */
  endReason: string | null;
}

const note = (text: string): Line => ({ who: "note", text });

/**
 * Ask for a pass, as `warden override` does: pick a blocked app (the `arg` key, or the only
 * one, is opened at once), say why, and read what the desk decided. The daemon runs the
 * model and holds every limit; this only talks. An open conversation is closed when the
 * user presses Close or leaves the tab.
 */
export function OverrideScreen({ arg }: ScreenProps) {
  const api = useApi();
  const poll = usePolled(() => api.status(), 2000);
  const [conversation, setConversation] = useState<Conversation | null>(null);
  const [message, setMessage] = useState<string | null>(null);
  const [opening, setOpening] = useState(false);
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const openId = useRef<string | null>(null);
  const tried = useRef(false); // the arg, or the only blocked app, is opened once
  const lastStatus = useRef<Status | null>(null);
  if (poll.result?.ok) lastStatus.current = poll.result.value;

  const open = async (key: string) => {
    setOpening(true);
    setMessage(null);
    const reply = await api.overrideOpen(key);
    if (!live.current) {
      if (reply.ok) void api.overrideClose(reply.value.id); // left the tab meanwhile
      return;
    }
    setOpening(false);
    if (!reply.ok) {
      setMessage(errorText(reply));
      return;
    }
    openId.current = reply.value.id;
    setConversation({ opened: reply.value, lines: [], over: false, fallback: 0, endReason: null });
  };

  useEffect(() => {
    live.current = true;
    if (arg !== null && !tried.current) {
      tried.current = true;
      void open(arg);
    }
    return () => {
      live.current = false;
      const id = openId.current;
      openId.current = null;
      if (id !== null) void api.overrideClose(id);
    };
    // Once per visit: `go` gives the screen a new key for a new arg.
  }, []);

  useEffect(() => {
    const result = poll.result;
    if (tried.current || result === null) return;
    tried.current = true;
    const blocked = result.ok ? (result.value.session?.blocked ?? []) : [];
    const only = blocked.length === 1 ? blocked[0] : undefined;
    if (only !== undefined) void open(only.key);
  }, [poll.result]);

  /** Adds to the conversation `id`, unless it was closed meanwhile. */
  const update = (id: string, change: (c: Conversation) => Conversation) => {
    if (!live.current || openId.current !== id) return;
    setConversation((c) => (c !== null && c.opened.id === id ? change(c) : c));
  };

  const close = () => {
    const id = openId.current;
    openId.current = null;
    if (id !== null) void api.overrideClose(id);
    setConversation(null);
    setBusy(false);
    poll.refresh();
  };

  if (conversation !== null) {
    const say = async (text: string) => {
      const id = conversation.opened.id;
      setBusy(true);
      update(id, (c) => ({ ...c, lines: [...c.lines, { who: "you", text }] }));
      const reply = await api.overrideSay(id, text);
      if (openId.current !== id || !live.current) return;
      if (!reply.ok) {
        setBusy(false);
        update(id, (c) => ({ ...c, lines: [...c.lines, note(errorText(reply))] }));
        return;
      }
      const outcome = await outcomeOf(conversation.opened, reply.value);
      setBusy(false);
      update(id, (c) => ({
        ...c,
        lines: [...c.lines, ...outcome.lines],
        over: outcome.over,
        fallback: outcome.fallback,
        endReason: outcome.endReason,
      }));
    };

    /** What `warden override` makes of a reply (`_talk`, `_decided`, `_model_failed`). */
    const outcomeOf = async (
      opened: OverrideOpened,
      reply: OverrideReply,
    ): Promise<{ lines: Line[]; over: boolean; fallback: number; endReason: string | null }> => {
      const lines: Line[] = [];
      if (reply.text) lines.push({ who: "warden", text: reply.text });
      const name = oneLine(opened.app.name);
      if (reply.failed !== null) {
        const why = oneLine(reply.failed);
        const backend = lastStatus.current?.model.backend;
        const label = backend ? ` (${backend})` : "";
        lines.push(
          note(
            reply.unreachable
              ? `Can't reach the model${label}: ${why}.`
              : `The model gave no usable answer (${why}).`,
          ),
        );
        if (reply.fallback <= 0) lines.push(note("Nothing changed."));
        return { lines, over: true, fallback: Math.max(0, reply.fallback), endReason: null };
      }
      const decision = reply.decision;
      if (decision !== null) {
        if (decision.action === "grant") {
          lines.push(
            note(
              reply.applied
                ? passLine(name, reply)
                : withStop(`No pass: ${reply.why ?? "the daemon refused it"}`),
            ),
          );
        } else if (decision.action === "deny") {
          lines.push(note(`Denied: ${decision.reason}`), note("Nothing changed."));
        } else {
          // as `warden override`: "End the session now? [Y/n]" before ending it
          return { lines, over: true, fallback: 0, endReason: decision.reason };
        }
        return { lines, over: true, fallback: 0, endReason: null };
      }
      if (reply.over) {
        lines.push(note(`No decision after ${opened.max_turns} replies: nothing changed.`));
        return { lines, over: true, fallback: 0, endReason: null };
      }
      if (!reply.text) {
        lines.push({ who: "warden", text: "(no usable answer: try saying it another way)" });
      }
      return { lines, over: false, fallback: 0, endReason: null };
    };

    /** The desk decided to end the session: the daemon leaves that to its client. */
    const endSession = async (reason: string): Promise<string> => {
      const session: SessionStatus | null = lastStatus.current?.session ?? null;
      const ended = await api.end(reason);
      if (!ended.ok) return errorText(ended);
      if (!ended.value.stopped) return "No session is running.";
      return endedLine(session?.task ?? null, session?.remaining_s ?? null);
    };

    /** The user's answer to "End the session now?". */
    const answerEnd = async (yes: boolean) => {
      const id = conversation.opened.id;
      const reason = conversation.endReason;
      if (reason === null) return;
      let line = "The session goes on.";
      if (yes) {
        setBusy(true);
        line = await endSession(reason);
        if (openId.current !== id || !live.current) return;
        setBusy(false);
      }
      update(id, (c) => ({ ...c, lines: [...c.lines, note(line)], endReason: null }));
    };

    const takeFallback = async () => {
      const id = conversation.opened.id;
      const name = oneLine(conversation.opened.app.name);
      setBusy(true);
      const reply = await api.overrideFallback(id);
      if (openId.current !== id || !live.current) return;
      setBusy(false);
      let line: string;
      if (reply.ok && reply.value.applied) line = passLine(name, reply.value);
      else if (reply.ok) line = withStop(`No pass: ${reply.value.why ?? "refused"}`);
      else line = withStop(`No pass: ${reply.notRunning ? NOT_RUNNING : oneLine(reply.error)}`);
      update(id, (c) => ({ ...c, lines: [...c.lines, note(line)], fallback: 0 }));
    };

    const blocked = lastStatus.current?.session?.blocked.find(
      (b) => b.key === conversation.opened.app.key,
    );
    return (
      <Talk
        conversation={conversation}
        blocked={blocked}
        busy={busy}
        onSay={(text) => void say(text)}
        onFallback={() => void takeFallback()}
        onEnd={(yes) => void answerEnd(yes)}
        onClose={close}
      />
    );
  }

  return (
    <>
      {message === null ? null : <p>{message}</p>}
      {opening ? (
        <p>Opening…</p>
      ) : (
        <Blocked result={poll.result} onOpen={(key) => void open(key)} />
      )}
    </>
  );
}

function Blocked({
  result,
  onOpen,
}: {
  result: Result<Status> | null;
  onOpen: (key: string) => void;
}) {
  if (result === null) return null;
  if (!result.ok) return <p>{errorText(result)}</p>;
  const session = result.value.session;
  if (session === null) return <p>No session is running.</p>;
  if (session.blocked.length === 0) {
    return <p>Nothing is blocked right now, so there's nothing to override.</p>;
  }
  return (
    <>
      <p>
        {session.overrides_left > 0
          ? overridesLine(session.overrides_left, session.overrides_max)
          : `You've used all ${session.overrides_max} overrides this session.`}
      </p>
      <h2>Blocked now</h2>
      <table>
        <thead>
          <tr>
            <th scope="col">App</th>
            <th scope="col">State</th>
            <th scope="col"></th>
          </tr>
        </thead>
        <tbody>
          {session.blocked.map((b) => (
            <tr key={b.key}>
              <td>{b.name}</td>
              <td>{blockedText(b)}</td>
              <td>
                <button type="button" onClick={() => onOpen(b.key)}>
                  Ask for a pass
                </button>
              </td>
            </tr>
          ))}
        </tbody>
      </table>
    </>
  );
}

function Talk({
  conversation,
  blocked,
  busy,
  onSay,
  onFallback,
  onEnd,
  onClose,
}: {
  conversation: Conversation;
  blocked: BlockedApp | undefined;
  busy: boolean;
  onSay: (text: string) => void;
  onFallback: () => void;
  onEnd: (yes: boolean) => void;
  onClose: () => void;
}) {
  const [text, setText] = useState("");
  const question = useId();
  const { opened, lines, over, fallback, endReason } = conversation;
  const name = oneLine(opened.app.name);

  const send = (event: FormEvent) => {
    event.preventDefault();
    const said = text.trim();
    if (busy || said === "") return;
    setText("");
    onSay(said);
  };

  return (
    <>
      <p>
        Blocked: {name} ({blockedText(blocked ?? { status: opened.app.status, strikes: 0 })})
      </p>
      <p id={question}>Why do you need {name}?</p>
      <p>{overridesLine(opened.overrides_left, opened.overrides_max)}</p>
      <section aria-label="Conversation" aria-live="polite">
        {lines.map((line, i) => (
          <p key={i}>
            {line.who === "you" ? "You: " : line.who === "warden" ? "Warden: " : ""}
            {line.text}
          </p>
        ))}
        {busy ? <p>Warden is thinking…</p> : null}
      </section>
      {over ? null : (
        <form onSubmit={send}>
          <p>
            <input
              type="text"
              size={60}
              maxLength={2000}
              aria-labelledby={question}
              value={text}
              autoFocus
              onChange={(event) => setText(event.target.value)}
            />{" "}
            <button type="submit" disabled={busy}>
              Send
            </button>
          </p>
        </form>
      )}
      {endReason === null ? null : (
        <>
          <p>End the session now?</p>
          <p>
            <button type="button" disabled={busy} onClick={() => onEnd(true)}>
              End session
            </button>{" "}
            <button type="button" disabled={busy} onClick={() => onEnd(false)}>
              Keep working
            </button>
          </p>
        </>
      )}
      <p>
        {fallback > 0 ? (
          <>
            <button type="button" disabled={busy} onClick={onFallback}>
              Take a {fallback}-minute pass
            </button>{" "}
          </>
        ) : null}
        <button type="button" onClick={onClose}>
          Close
        </button>
      </p>
    </>
  );
}
