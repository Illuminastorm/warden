// Tests for extension/background.js, run by `node --test` (tests/test_extension_js.py runs
// them under pytest). The script is loaded into a fresh VM context with stand-ins for the
// chrome.* APIs and WebSocket, so no browser and no network are involved.
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { test } from "node:test";
import vm from "node:vm";

const SOURCE = readFileSync(new URL("../../extension/background.js", import.meta.url), "utf8");

function event() {
  const listeners = [];
  return { listeners, addListener: (fn) => listeners.push(fn) };
}

// A worker with its own chrome.storage contents; `sockets` lists every WebSocket it opened.
function load(stored = { token: "t0k3n", port: 8765 }) {
  const sockets = [];
  class FakeWebSocket {
    static CONNECTING = 0;
    static OPEN = 1;
    static CLOSING = 2;
    static CLOSED = 3;
    constructor(url) {
      this.url = url;
      this.readyState = FakeWebSocket.CONNECTING;
      this.sent = [];
      sockets.push(this);
    }
    send(data) {
      this.sent.push(data);
    }
    close() {
      this.readyState = FakeWebSocket.CLOSED;
      this.onclose?.();
    }
  }
  const timers = new Set();
  const chrome = {
    storage: {
      // like the real one: the answer comes back on a later turn of the event loop
      local: { get: () => new Promise((resolve) => setImmediate(() => resolve({ ...stored }))) },
      onChanged: event(),
    },
    tabs: { onActivated: event(), onUpdated: event(), query: async () => [], get: async () => ({}) },
    windows: { onFocusChanged: event(), getLastFocused: async () => ({ id: 1, focused: true }) },
    runtime: {
      onMessage: event(),
      onStartup: event(),
      onInstalled: event(),
      getURL: (path) => `chrome-extension://warden/${path}`,
    },
    alarms: { create: () => {}, onAlarm: event() },
  };
  const context = vm.createContext({
    chrome,
    WebSocket: FakeWebSocket,
    URL,
    URLSearchParams,
    console: { warn: () => {}, log: () => {} },
    // timers are recorded so a test can't leave the process waiting on a reconnect
    setTimeout: (fn, ms) => {
      const id = setTimeout(fn, ms);
      timers.add(id);
      return id;
    },
    clearTimeout: (id) => clearTimeout(id),
    setInterval: (fn, ms) => {
      const id = setInterval(fn, ms);
      timers.add(id);
      return id;
    },
    clearInterval: (id) => clearInterval(id),
  });
  vm.runInContext(SOURCE, context, { filename: "background.js" });
  const stop = () => timers.forEach((id) => (clearTimeout(id), clearInterval(id)));
  return { chrome, sockets, stop, connect: chrome.runtime.onInstalled.listeners[0] };
}

const settle = () => new Promise((resolve) => setTimeout(resolve, 20));

test("overlapping connects open one socket", async () => {
  // The script's own top-level connect() is still waiting on storage; onInstalled fires.
  const worker = load();
  await worker.connect();
  await settle();
  assert.equal(worker.sockets.length, 1);
  worker.stop();
});

test("the options page's status poll while connecting opens no second socket", async () => {
  const worker = load();
  const reply = [];
  worker.chrome.runtime.onMessage.listeners[0]({ type: "status" }, null, (r) => reply.push(r));
  await settle();
  assert.equal(worker.sockets.length, 1);
  assert.equal(JSON.stringify(reply), JSON.stringify([{ connected: false }])); // VM realm objects
  worker.stop();
});

test("a closed socket can be replaced", async () => {
  const worker = load();
  await settle();
  assert.equal(worker.sockets.length, 1);
  worker.sockets[0].close(); // schedules a reconnect after the backoff...
  await worker.connect(); // ...but an alarm or the options page may come first
  await settle();
  assert.equal(worker.sockets.length, 2);
  worker.stop();
});

test("no token: no socket, and a later connect with a token still works", async () => {
  const stored = { port: 8765 };
  const worker = load(stored);
  await settle();
  assert.equal(worker.sockets.length, 0);
  stored.token = "t0k3n";
  await worker.connect();
  assert.equal(worker.sockets.length, 1);
  assert.equal(worker.sockets[0].url, "ws://127.0.0.1:8765/");
  worker.stop();
});
