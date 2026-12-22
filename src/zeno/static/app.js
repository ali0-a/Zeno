"use strict";
const $ = (id) => document.getElementById(id);
const active = new Set(["running", "paused", "awaiting_approval", "stopping"]);
const themeButtons = document.querySelectorAll("[data-theme-choice]");
const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
let selectedTheme = localStorage.getItem("zeno_theme");

function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  themeButtons.forEach(button => {
    button.setAttribute("aria-pressed", String(button.dataset.themeChoice === theme));
  });
}

themeButtons.forEach(button => button.addEventListener("click", () => {
  selectedTheme = button.dataset.themeChoice;
  localStorage.setItem("zeno_theme", selectedTheme);
  applyTheme(selectedTheme);
}));
if (!["light", "dark"].includes(selectedTheme)) selectedTheme = null;
applyTheme(selectedTheme || (systemTheme.matches ? "dark" : "light"));
systemTheme.addEventListener("change", event => {
  if (!selectedTheme) applyTheme(event.matches ? "dark" : "light");
});

let token = sessionStorage.getItem("zeno_token") || "";
const hash = new URLSearchParams(location.hash.slice(1));
if (hash.has("token")) {
  token = hash.get("token");
  sessionStorage.setItem("zeno_token", token);
  history.replaceState(null, "", location.pathname);
}
let state = null, screenUrl = null, pendingKey = "", stateBusy = false, screenBusy = false, lastEventKey = "";
let selectedHistory = null;
const names = {running:"Working", paused:"Paused", awaiting_approval:"Your input", stopping:"Stopping…",
  completed:"Agent finished", failed:"Needs attention", stopped:"Stopped", limit_reached:"Limit reached"};
function toast(message) {
  $("toast").textContent = message; $("toast").classList.remove("hidden");
  clearTimeout(toast.timer); toast.timer = setTimeout(() => $("toast").classList.add("hidden"), 6000);
}
async function api(path, options = {}) {
  const response = await fetch(path, {...options, headers:{"X-Zeno-Token":token,
    ...(options.body ? {"Content-Type":"application/json"} : {}), ...options.headers}});
  if (response.status === 401) { $("connect").classList.remove("hidden"); throw new Error("Connect to your dashboard first."); }
  if (!response.ok) {
    let detail = "Request failed.";
    try { const body = await response.json(); detail = typeof body.detail === "string" ? body.detail : "Check your input."; } catch {}
    throw new Error(detail);
  }
  return response;
}
async function post(path, body) { return (await api(path, {method:"POST", body:JSON.stringify(body)})).json(); }
function canManual() { const job = state?.current; return !job || !active.has(job.status) || job.status === "paused"; }
function node(tag, text, className) {
  const item = document.createElement(tag); if (text !== undefined) item.textContent = text;
  if (className) item.className = className; return item;
}
function render() {
  if (!state) return;
  const current = state.current, busy = current && active.has(current.status);
  if (busy) selectedHistory = null;
  const job = selectedHistory || current;
  const conversation = $("conversation");
  const follow = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 80;
  $("connect").classList.add("hidden");
  $("computer-label").textContent = state.computer;
  $("model-label").textContent = state.model === "anthropic/claude-haiku-5.5" ? "Claude Haiku 5.5" : state.model;
  $("view-label").textContent = state.backend === "browser" ? "Browser preview" : state.computer;
  $("status").textContent = job ? names[job.status] || job.status : "Ready";
  $("status").dataset.state = job?.status || "ready";
  $("steps").textContent = `${job?.steps || 0} / ${state.max_steps} steps`;
  $("browser-status").classList.toggle("hidden", !state.browser);
  if (state.browser) {
    const tabs = state.browser.tabs || [];
    $("browser-tabs").textContent = `${tabs.length} ${tabs.length === 1 ? "tab" : "tabs"}`;
    $("browser-url").textContent = state.browser.url || "";
    $("browser-url").title = state.browser.url || "";
  }
  $("send").disabled = Boolean(busy);
  $("pause").disabled = !current || !["running", "paused"].includes(current.status);
  $("pause").textContent = current?.status === "paused" ? "▶ Resume" : "Ⅱ Pause";
  $("stop").disabled = !busy || current.status === "stopping";
  $("practice").disabled = Boolean(busy) || state.backend !== "browser";
  $("screen-wrap").classList.toggle("manual", canManual());
  document.querySelectorAll(".manual-key, #manual-form button, #manual-text").forEach(el => el.disabled = !canManual());
  const showJob = Boolean(job);
  document.querySelector(".welcome").classList.toggle("hidden", showJob);
  $("practice").classList.toggle("hidden", Boolean(busy) || state.backend !== "browser");
  $("task-prompt").classList.toggle("hidden", !showJob);
  $("task-prompt").textContent = job?.prompt || "";
  $("result").classList.toggle("hidden", !job?.summary);
  $("result").textContent = job?.summary || "";
  $("plan").classList.toggle("hidden", !job?.plan);
  $("plan").replaceChildren();
  if (job?.plan) {
    $("plan").append(node("strong", "Plan"));
    for (const [items, symbol] of [[job.plan.completed, "✓"], [job.plan.next_steps, "○"]]) {
      for (const item of items) {
        const row = node("div", undefined, "plan-item");
        row.append(node("span", symbol), node("span", item));
        $("plan").append(row);
      }
    }
  }
  $("artifacts").classList.toggle("hidden", !job?.artifacts?.length);
  $("artifacts").replaceChildren();
  for (const artifact of job?.artifacts || []) {
    const button = node("button", `↓ ${artifact.name}`, "button secondary");
    button.addEventListener("click", () => downloadArtifact(job.id, artifact.name));
    $("artifacts").append(button);
  }
  $("timeline").replaceChildren();
  const events = (job?.events || []).filter(event => event.kind !== "thinking").slice(-9);
  for (const event of events) {
    const row = node("div", undefined, "event");
    row.append(node("span", event.kind === "error" ? "!" : event.kind === "thinking" ? "·" : "✓", "event-icon"));
    const content = node("div"); content.append(node("strong", event.message));
    content.append(node("small", new Date(event.at).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"})));
    row.append(content); $("timeline").append(row);
  }
  $("history").replaceChildren();
  if (!state.tasks.length) $("history").append(node("p", "No tasks yet"));
  for (const task of state.tasks.slice(0, 12)) {
    const item = node("button", task.prompt); item.title = `${names[task.status] || task.status} · ${task.prompt}`;
    item.addEventListener("click", async () => {
      if (busy) { toast("Finish or stop the current task before viewing history."); return; }
      try {
        selectedHistory = await (await api(`/api/tasks/${task.id}`)).json();
        render();
      } catch (error) { toast(error.message); }
    });
    $("history").append(item);
  }
  $("approval").classList.toggle("hidden", !current?.pending);
  if (current?.pending) {
    $("approval-question").textContent = current.pending.question;
    $("approval-action").textContent = current.pending.action ? JSON.stringify(current.pending.action, null, 2) : "";
    const key = current.id + ":" + current.events.length;
    if (pendingKey !== key) { $("reply").value = ""; pendingKey = key; }
  }
  const eventKey = `${job?.id || ""}:${job?.events.length || 0}`;
  if (eventKey !== lastEventKey && follow) conversation.scrollTop = conversation.scrollHeight;
  lastEventKey = eventKey;
}
async function downloadArtifact(taskId, filename) {
  try {
    const response = await api(`/api/tasks/${taskId}/files/${encodeURIComponent(filename)}`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url; link.download = filename; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { toast(error.message); }
}
async function refreshState() {
  if (!token || stateBusy) { if (!token) $("connect").classList.remove("hidden"); return; }
  stateBusy = true;
  try { state = await (await api("/api/state")).json(); render(); }
  catch (error) { if (!$("connect").classList.contains("hidden")) return; toast(error.message); }
  finally { stateBusy = false; }
}
async function refreshScreen() {
  if (!token || screenBusy || !$("connect").classList.contains("hidden")) return;
  screenBusy = true;
  try {
    const blob = await (await api("/api/screen")).blob();
    const previous = screenUrl; screenUrl = URL.createObjectURL(blob);
    $("screen").src = screenUrl; $("screen").style.display = "block"; $("screen-placeholder").classList.add("hidden");
    if (previous) URL.revokeObjectURL(previous);
  } catch { $("screen-placeholder").textContent = "Waiting for a fresh screenshot…"; }
  finally { screenBusy = false; }
}
$("connect-form").addEventListener("submit", async (event) => {
  event.preventDefault(); token = $("access-token").value.trim(); sessionStorage.setItem("zeno_token", token);
  await refreshState(); await refreshScreen();
});
$("task-form").addEventListener("submit", async (event) => {
  event.preventDefault();
  try { await post("/api/tasks", {prompt:$("prompt").value, mode:$("mode").value}); selectedHistory = null; $("prompt").value = ""; await refreshState(); }
  catch (error) { toast(error.message); }
});
$("mode").addEventListener("change", () => {
  $("mode-help").textContent = $("mode").value === "review" ? "Approve each input."
    : "Actions run without individual approval.";
});
$("prompt").addEventListener("keydown", event => { if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) $("task-form").requestSubmit(); });
$("new-task").addEventListener("click", () => { selectedHistory = null; render(); $("prompt").value = ""; $("prompt").focus(); });
$("practice").addEventListener("click", async () => {
  try { await post("/api/reset-fixture", {}); $("prompt").value = 'In the practice form, type "Hello from Zeno" into Your note and click Save note. Confirm the saved receipt.';
    $("prompt").focus(); await refreshScreen(); } catch (error) { toast(error.message); }
});
async function control(command, answer = "") {
  try { await post(`/api/tasks/${state.current.id}/control`, {command, answer}); await refreshState(); }
  catch (error) { toast(error.message); }
}
$("pause").addEventListener("click", () => control(state.current.status === "paused" ? "resume" : "pause"));
$("stop").addEventListener("click", () => control("stop"));
$("approve").addEventListener("click", () => control("answer", $("reply").value.trim() || "approve"));
$("deny").addEventListener("click", () => control("answer", "deny"));
async function manual(action) {
  try { await post("/api/manual", action); await refreshScreen(); } catch (error) { toast(error.message); }
}
$("screen").addEventListener("click", event => {
  if (!canManual()) { toast("Pause Zeno before taking control."); return; }
  const image = $("screen"), rect = image.getBoundingClientRect();
  const scale = Math.min(rect.width / image.naturalWidth, rect.height / image.naturalHeight);
  const x = Math.floor((event.clientX - rect.left - (rect.width - image.naturalWidth * scale) / 2) / scale);
  const y = Math.floor((event.clientY - rect.top - (rect.height - image.naturalHeight * scale) / 2) / scale);
  if (x >= 0 && y >= 0 && x < image.naturalWidth && y < image.naturalHeight) manual({action:"click", x, y});
});
document.querySelectorAll(".manual-key").forEach(button => button.addEventListener("click", () => manual({action:"key", keys:button.dataset.keys.split(",")})));
$("manual-form").addEventListener("submit", event => { event.preventDefault(); const text = $("manual-text").value;
  if (text) { manual({action:"type", text}); $("manual-text").value = ""; }
});
refreshState().then(refreshScreen);
setInterval(refreshState, 1000); setInterval(refreshScreen, 1200);
