// Warden extension service worker (BUILD_PLAN Chunk 10).
// Reports the active tab to the local Warden server as domain + path + title: never the
// query string, fragment or page content. Obeys "redirect" by opening blocked.html.
"use strict";

const DEFAULT_PORT = 8765;
const KEEPALIVE_MS = 20_000; // MV3 service workers sleep after ~30 s idle; traffic keeps it up
const MAX_BACKOFF_MS = 30_000;
const ALARM = "warden-reconnect";

let ws = null;
let authed = false;
let backoffMs = 1_000;
let keepalive = null;
let reconnectTimer = null;
let connecting = false; // a connect() is waiting on storage: another one must not start
let lastSent = "";

async function settings() {
  const { token = "", port = DEFAULT_PORT } = await chrome.storage.local.get(["token", "port"]);
  return { token, port: Number.isInteger(port) ? port : DEFAULT_PORT };
}

// Opens the socket unless one is open or opening. The check and `connecting = true` happen
// before the first await, so calls that overlap (the top-level call, onInstalled, an alarm,
// the options page's status poll) can't each open a socket and orphan all but the last.
async function connect() {
  if (connecting) return;
  if (ws && (ws.readyState === WebSocket.CONNECTING || ws.readyState === WebSocket.OPEN)) return;
  connecting = true;
  try {
    await openSocket();
  } finally {
    connecting = false;
  }
}

async function openSocket() {
  clearTimeout(reconnectTimer);
  const { token, port } = await settings();
  if (!token) {
    console.warn("Warden: no token set; open the extension's options page");
    return;
  }
  let sock;
  try {
    sock = new WebSocket(`ws://127.0.0.1:${port}/`);
  } catch (e) {
    scheduleReconnect();
    return;
  }
  ws = sock;
  authed = false;
  sock.onopen = () => sock.send(JSON.stringify({ type: "hello", token }));
  sock.onmessage = (ev) => onMessage(sock, ev.data);
  sock.onerror = () => {}; // onclose follows
  sock.onclose = () => {
    if (ws !== sock) return;
    ws = null;
    authed = false;
    clearInterval(keepalive);
    scheduleReconnect();
  };
}

function scheduleReconnect() {
  clearTimeout(reconnectTimer);
  reconnectTimer = setTimeout(connect, backoffMs);
  backoffMs = Math.min(backoffMs * 2, MAX_BACKOFF_MS);
}

function send(msg) {
  if (ws && authed && ws.readyState === WebSocket.OPEN) {
    ws.send(JSON.stringify(msg));
    return true;
  }
  return false;
}

function onMessage(sock, data) {
  let msg;
  try {
    msg = JSON.parse(data);
  } catch {
    return;
  }
  if (msg.type === "hello_ok") {
    authed = true;
    backoffMs = 1_000;
    clearInterval(keepalive);
    keepalive = setInterval(() => send({ type: "ping" }), KEEPALIVE_MS);
    lastSent = "";
    reportActiveTab();
  } else if (msg.type === "redirect" && Number.isInteger(msg.tab_id) && typeof msg.task === "string") {
    redirect(msg.tab_id, msg.task);
  }
}

// Only scheme-checked hostname and pathname leave the browser.
function describe(tab, focused) {
  let domain = "";
  let path = "";
  try {
    const u = new URL(tab.url || tab.pendingUrl || "");
    if (u.protocol === "http:" || u.protocol === "https:") {
      domain = u.hostname;
      path = u.pathname;
    }
  } catch {
    // not a URL: report as a browser page
  }
  // audible: the tab is playing sound, so it counts even when the browser isn't in front.
  const audible = Boolean(tab.audible);
  return { type: "tab", tab_id: tab.id, domain, path, title: tab.title || "", focused, audible };
}

async function reportActiveTab() {
  try {
    const win = await chrome.windows.getLastFocused();
    const [tab] = await chrome.tabs.query({ active: true, windowId: win.id });
    if (!tab || tab.id === undefined || tab.id < 0) return;
    const msg = describe(tab, Boolean(win.focused));
    const key = JSON.stringify(msg);
    if (key !== lastSent && send(msg)) lastSent = key;
  } catch (e) {
    console.warn("Warden: could not read the active tab", e);
  }
}

async function redirect(tabId, task) {
  try {
    const tab = await chrome.tabs.get(tabId);
    const from = describe(tab, false).domain;
    const params = new URLSearchParams({ task: task.slice(0, 200), from });
    await chrome.tabs.update(tabId, { url: chrome.runtime.getURL("blocked.html") + "?" + params });
  } catch (e) {
    console.warn("Warden: redirect failed", e);
  }
}

chrome.tabs.onActivated.addListener(reportActiveTab);
chrome.tabs.onUpdated.addListener((_id, change, tab) => {
  const changed = change.url || change.title || change.status === "complete";
  if (tab.active && (changed || change.audible !== undefined)) reportActiveTab();
});
chrome.windows.onFocusChanged.addListener(reportActiveTab);

chrome.storage.onChanged.addListener((changes, area) => {
  if (area === "local" && (changes.token || changes.port)) {
    if (ws) ws.close();
    backoffMs = 1_000;
    setTimeout(connect, 100);
  }
});

chrome.runtime.onMessage.addListener((msg, _sender, reply) => {
  if (msg && msg.type === "status") {
    if (!authed) {
      backoffMs = 1_000;
      connect(); // the options page is open: retry now rather than after the backoff
    }
    reply({ connected: authed });
  }
});

// A backstop: if the worker slept and lost its socket, the alarm wakes it to reconnect.
chrome.alarms.create(ALARM, { periodInMinutes: 0.5 });
chrome.alarms.onAlarm.addListener((alarm) => {
  if (alarm.name === ALARM) connect();
});
chrome.runtime.onStartup.addListener(connect);
chrome.runtime.onInstalled.addListener(connect);
connect();
