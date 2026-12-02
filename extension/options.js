"use strict";
const tokenEl = document.getElementById("token");
const portEl = document.getElementById("port");
const statusEl = document.getElementById("status");

async function showStatus() {
  try {
    const { connected } = await chrome.runtime.sendMessage({ type: "status" });
    statusEl.textContent = connected ? "connected to Warden" : "not connected";
  } catch {
    statusEl.textContent = "not connected";
  }
}

chrome.storage.local.get(["token", "port"]).then(({ token = "", port = 8765 }) => {
  tokenEl.value = token;
  portEl.value = port;
  showStatus();
});

document.getElementById("save").addEventListener("click", async () => {
  const port = Number.parseInt(portEl.value, 10);
  await chrome.storage.local.set({
    token: tokenEl.value.trim(),
    port: port >= 1 && port <= 65535 ? port : 8765,
  });
  statusEl.textContent = "saved, connecting...";
  setTimeout(showStatus, 1500);
});
