"use strict";
// Task and domain come from the URL: set as text, never as HTML.
const params = new URLSearchParams(location.search);
const task = (params.get("task") || "").slice(0, 200);
const from = (params.get("from") || "").slice(0, 253);
if (task) {
  document.getElementById("task").textContent = task;
  document.title = `Blocked by Warden: ${task}`;
}
if (from) {
  document.getElementById("domain").textContent = from;
  document.getElementById("from").hidden = false;
}
