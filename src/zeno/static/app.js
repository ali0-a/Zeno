"use strict";
const $ = id => document.getElementById(id);
const active = new Set(["running", "paused", "awaiting_approval", "stopping"]);
const names = {running:"Working", paused:"Paused", awaiting_approval:"Your input", stopping:"Stopping…",
  completed:"Done", failed:"Needs attention", stopped:"Stopped", limit_reached:"Limit reached"};
const themeButtons = document.querySelectorAll("[data-theme-choice]");
const systemTheme = window.matchMedia("(prefers-color-scheme: dark)");
let selectedTheme = localStorage.getItem("zeno_theme");
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  themeButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.themeChoice === theme)));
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
let state = null, selectedChat = null, turns = [], initialized = false;
let stateBusy = false, screenBusy = false, screenUrl = null, drawerOpen = false;
let view = "chat", renderedTrash = "";
let selectionVersion = 0, pendingKey = "", renderedThread = "", renderedHistory = "", renderedActivity = "";
const computerSeen = new Set();
const submittedJobs = new Set();

function toast(message) {
  $("toast").textContent = message;
  $("toast").classList.remove("hidden");
  clearTimeout(toast.timer);
  toast.timer = setTimeout(() => $("toast").classList.add("hidden"), 6000);
}
async function api(path, options = {}) {
  const response = await fetch(path, {...options, headers:{"X-Zeno-Token":token,
    ...(options.body ? {"Content-Type":"application/json"} : {}), ...options.headers}});
  if (response.status === 401) {
    $("connect").classList.remove("hidden");
    throw new Error("Connect to your dashboard first.");
  }
  if (!response.ok) {
    let detail = "Request failed.";
    try {
      const body = await response.json();
      detail = typeof body.detail === "string" ? body.detail : "Check your input.";
    } catch {}
    throw new Error(detail);
  }
  return response;
}
async function post(path, body, method="POST") {
  return (await api(path, {method, body:JSON.stringify(body)})).json();
}
function node(tag, text, className) {
  const item = document.createElement(tag);
  if (text !== undefined) item.textContent = text;
  if (className) item.className = className;
  return item;
}
function canManual() {
  const job = state?.current;
  return !job || !active.has(job.status) || job.status === "paused";
}
function setDrawer(open) {
  drawerOpen = open;
  $("computer-panel").classList.toggle("hidden", !open);
  $("workspace").classList.toggle("drawer-open", open);
  $("computer-toggle").setAttribute("aria-expanded", String(open));
  if (open) refreshScreen();
}
function mergeCurrent() {
  const job = state?.current;
  if (!job || job.chat_id !== selectedChat) return;
  const index = turns.findIndex(turn => turn.id === job.id);
  if (index < 0) turns.push(job);
  else turns[index] = job;
  if (job.used_computer && (active.has(job.status) || submittedJobs.has(job.id)) && !computerSeen.has(job.id)) {
    computerSeen.add(job.id);
    setDrawer(true);
  }
}
async function selectChat(chatId) {
  const version = ++selectionVersion;
  view = "chat";
  selectedChat = chatId;
  turns = [];
  renderedThread = "";
  setDrawer(false);
  $("sidebar").classList.remove("mobile-open");
  if (chatId) sessionStorage.setItem("zeno_chat", chatId);
  else sessionStorage.removeItem("zeno_chat");
  render();
  if (!chatId) return;
  try {
    const chat = await (await api(`/api/chats/${chatId}`)).json();
    if (version !== selectionVersion) return;
    turns = chat.turns || [];
    mergeCurrent();
    if (state?.current?.chat_id === chatId && active.has(state.current.status) && state.current.used_computer) {
      computerSeen.add(state.current.id);
      setDrawer(true);
    }
    render();
    $("conversation").scrollTop = $("conversation").scrollHeight;
  } catch (error) { toast(error.message); }
}
function renderHistory() {
  const key = JSON.stringify([state.chats, selectedChat, view]);
  if (key === renderedHistory) return;
  renderedHistory = key;
  $("history").replaceChildren();
  if (!state.chats?.length) $("history").append(node("p", "No chats yet"));
  for (const chat of state.chats || []) {
    const row = node("div", undefined, "chat-row");
    row.classList.toggle("selected-chat", selectedChat === chat.id);
    const button = node("button", undefined, "chat-link");
    button.type = "button";
    button.classList.toggle("selected-chat", selectedChat === chat.id);
    if (selectedChat === chat.id) button.setAttribute("aria-current", "page");
    if (active.has(chat.status)) button.append(node("span", "●", "chat-status"));
    button.append(document.createTextNode(chat.title));
    button.title = chat.title;
    button.addEventListener("click", () => selectChat(chat.id));
    const remove = node("button", "×", "delete-chat");
    remove.type = "button";
    remove.setAttribute("aria-label", "Delete chat: " + chat.title);
    remove.title = "Move to Recently deleted";
    remove.disabled = active.has(chat.status);
    remove.addEventListener("click", async () => {
      try {
        await api(`/api/chats/${chat.id}`, {method:"DELETE"});
        if (selectedChat === chat.id) await selectChat(null);
        await refreshState();
        toast("Moved to Recently deleted.");
      } catch (error) { toast(error.message); }
    });
    row.append(button, remove);
    $("history").append(row);
  }
}
function renderTrash() {
  const deleted = state.deleted_chats || [];
  $("trash-count").textContent = String(deleted.length);
  $("trash-open").classList.toggle("active", view === "trash");
  $("trash-view").classList.toggle("hidden", view !== "trash");
  document.querySelector(".composer-area").classList.toggle("hidden", view === "trash");
  $("messages").classList.toggle("hidden", view === "trash");
  if (view !== "trash") return;
  $("welcome").classList.add("hidden");
  const days = deleted.map(chat => Math.max(0, Math.ceil((chat.expires_at * 1000 - Date.now()) / 86400000)));
  const key = JSON.stringify([deleted, days]);
  if (key === renderedTrash) return;
  renderedTrash = key;
  $("trash-list").replaceChildren();
  if (!deleted.length) $("trash-list").append(node("p", "No recently deleted chats."));
  deleted.forEach((chat, index) => {
    const row = node("div", undefined, "trash-item");
    const copy = node("div");
    copy.append(node("strong", chat.title), node("small", `${days[index]} ${days[index] === 1 ? "day" : "days"} remaining`));
    const restore = node("button", "Restore", "button secondary");
    restore.addEventListener("click", async () => {
      try {
        await post(`/api/chats/${chat.id}/restore`, {});
        await refreshState();
        toast("Chat restored.");
      } catch (error) { toast(error.message); }
    });
    row.append(copy, restore);
    $("trash-list").append(row);
  });
}
function planNode(plan) {
  const box = node("div", undefined, "task-plan");
  box.append(node("strong", "Plan"));
  for (const [items, symbol] of [[plan.completed, "✓"], [plan.next_steps, "○"]]) {
    for (const item of items || []) {
      const row = node("div", undefined, "plan-item");
      row.append(node("span", symbol), node("span", item));
      box.append(row);
    }
  }
  return box;
}
function renderThread() {
  const key = JSON.stringify([view, selectedChat, turns]);
  if (key === renderedThread) return;
  renderedThread = key;
  const conversation = $("conversation");
  const follow = conversation.scrollHeight - conversation.scrollTop - conversation.clientHeight < 120;
  $("welcome").classList.toggle("hidden", view === "trash" || turns.length > 0 || Boolean(selectedChat));
  $("messages").replaceChildren();
  for (const turn of turns) {
    const wrapper = node("article", undefined, "chat-turn");
    wrapper.append(node("div", turn.prompt, "task-prompt"));
    for (const reply of turn.replies || []) {
      const response = node("div", undefined, "chat-reply");
      response.append(node("p", reply.question, "reply-question"), node("div", reply.answer, "reply-answer"));
      wrapper.append(response);
    }
    const assistant = node("div", undefined, "assistant-block");
    assistant.append(node("span", "✳", "assistant-mark"));
    const content = node("div", undefined, "assistant-content");
    if (active.has(turn.status) || !turn.summary) {
      const status = node("div", undefined, "turn-status");
      if (active.has(turn.status)) status.append(node("span", undefined, "live-dot"));
      status.append(node("span", names[turn.status] || turn.status));
      content.append(status);
    }
    if (turn.plan) content.append(planNode(turn.plan));
    if (turn.summary) content.append(node("div", turn.summary, "result"));
    if (turn.artifacts?.length) {
      const files = node("div", undefined, "artifacts");
      for (const artifact of turn.artifacts) {
        const button = node("button", `↓ ${artifact.name}`, "button secondary");
        button.addEventListener("click", () => downloadArtifact(turn.id, artifact.name));
        files.append(button);
      }
      content.append(files);
    }
    assistant.append(content);
    wrapper.append(assistant);
    $("messages").append(wrapper);
  }
  if (follow) conversation.scrollTop = conversation.scrollHeight;
}
function renderActivity(current) {
  const events = (current?.events || []).filter(event => event.kind !== "thinking").slice(-10);
  const key = JSON.stringify(events);
  if (key === renderedActivity) return;
  renderedActivity = key;
  $("timeline").replaceChildren();
  for (const event of events) {
    const row = node("div", undefined, "event");
    row.append(node("span", event.kind === "error" ? "!" : "✓", "event-icon"));
    const content = node("div");
    content.append(node("strong", event.message));
    content.append(node("small", new Date(event.at).toLocaleTimeString([], {hour:"2-digit", minute:"2-digit"})));
    row.append(content);
    $("timeline").append(row);
  }
  $("timeline").scrollTop = $("timeline").scrollHeight;
}
function render() {
  if (!state) return;
  const current = state.current;
  const busy = Boolean(current && active.has(current.status));
  const sameChat = current?.chat_id === selectedChat;
  const title = view === "trash" ? "Recently deleted" : ((state.chats || []).find(chat => chat.id === selectedChat)?.title || turns[0]?.prompt || "New chat");
  $("connect").classList.add("hidden");
  $("chat-title").textContent = title;
  $("chat-title").title = title;
  $("model-label").textContent = state.model === "anthropic/claude-haiku-5.5" ? "Claude Haiku 5.5" : state.model;
  $("memory-indicator").textContent = state.memory_enabled ? "On" : "Off";
  $("active-task").classList.toggle("hidden", !busy || sameChat);
  $("status").textContent = busy ? (sameChat ? names[current.status] : "Another chat is running") : "Ready";
  $("send").disabled = busy;
  $("chat-stop").classList.toggle("hidden", !busy || !sameChat);
  $("chat-stop").disabled = current?.status === "stopping";
  $("prompt").placeholder = selectedChat ? "Reply to Zeno…" : "Ask Zeno…";
  $("practice").disabled = busy;
  $("practice").classList.toggle("hidden", state.backend !== "browser" && !state.allow_native);
  $("pause").disabled = !current || !["running", "paused"].includes(current.status);
  $("pause").textContent = current?.status === "paused" ? "▶ Resume" : "Ⅱ Pause";
  $("stop").disabled = !busy || current.status === "stopping";
  $("view-label").textContent = state.backend === "browser" ? "Browser preview" : state.computer;
  $("steps").textContent = `${current?.steps || 0} / ${state.max_steps} steps`;
  $("browser-status").classList.toggle("hidden", !state.browser);
  if (state.browser) {
    const tabs = state.browser.tabs || [];
    $("browser-tabs").textContent = `${tabs.length} ${tabs.length === 1 ? "tab" : "tabs"}`;
    $("browser-url").textContent = state.browser.url || "";
    $("browser-url").title = state.browser.url || "";
  }
  $("screen-wrap").classList.toggle("manual", canManual());
  document.querySelectorAll(".manual-key, #manual-form button, #manual-text").forEach(el => el.disabled = !canManual());
  $("approval").classList.toggle("hidden", !sameChat || !current?.pending);
  if (sameChat && current?.pending) {
    const permission = current.pending.kind === "permission";
    $("approval-heading").textContent = permission ? "Mac access needed" : "Approval needed";
    $("approve").textContent = permission ? "Retry connection" : "Approve / send";
    $("deny").textContent = permission ? "Cancel task" : "Decline";
    $("reply").classList.toggle("hidden", permission);
    $("approval-question").textContent = current.pending.question;
    $("approval-action").textContent = current.pending.action ? JSON.stringify(current.pending.action, null, 2) : "";
    const key = current.id + ":" + current.events.length;
    if (pendingKey !== key) { $("reply").value = ""; pendingKey = key; }
  }
  renderHistory();
  renderThread();
  renderTrash();
  renderActivity(current);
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
  try {
    state = await (await api("/api/state")).json();
    if (selectedChat && (state.deleted_chats || []).some(chat => chat.id === selectedChat)) {
      await selectChat(null);
    }
    if (!initialized) {
      initialized = true;
      const saved = sessionStorage.getItem("zeno_chat");
      const current = state.current;
      const existing = (state.chats || []).some(chat => chat.id === saved);
      await selectChat(current && active.has(current.status) ? current.chat_id : (existing ? saved : null));
    }
    mergeCurrent();
    render();
  } catch (error) {
    if ($("connect").classList.contains("hidden")) toast(error.message);
  } finally { stateBusy = false; }
}
async function refreshScreen() {
  if (!drawerOpen || !token || screenBusy || !$("connect").classList.contains("hidden")) return;
  screenBusy = true;
  try {
    const blob = await (await api("/api/screen")).blob();
    const previous = screenUrl;
    screenUrl = URL.createObjectURL(blob);
    $("screen").src = screenUrl;
    $("screen").style.display = "block";
    $("screen-placeholder").classList.add("hidden");
    if (previous) URL.revokeObjectURL(previous);
  } catch { $("screen-placeholder").textContent = "Waiting for a fresh screenshot…"; }
  finally { screenBusy = false; }
}
$("connect-form").addEventListener("submit", async event => {
  event.preventDefault();
  token = $("access-token").value.trim();
  sessionStorage.setItem("zeno_token", token);
  initialized = false;
  await refreshState();
});
$("task-form").addEventListener("submit", async event => {
  event.preventDefault();
  $("send").disabled = true;
  try {
    const job = await post("/api/tasks", {prompt:$("prompt").value, mode:$("mode").value, chat_id:selectedChat});
    submittedJobs.add(job.id);
    ++selectionVersion;
    setDrawer(false);
    if (selectedChat !== job.chat_id) turns = [];
    selectedChat = job.chat_id;
    sessionStorage.setItem("zeno_chat", selectedChat);
    if (!turns.some(turn => turn.id === job.id)) turns.push(job);
    state.current = job;
    $("prompt").value = "";
    render();
    await refreshState();
  } catch (error) { toast(error.message); render(); }
});
$("mode").addEventListener("change", () => {
  $("mode-help").textContent = $("mode").value === "review" ? "Approve each input." : "Actions run without individual approval.";
});
$("prompt").addEventListener("keydown", event => {
  if (event.key === "Enter" && (event.metaKey || event.ctrlKey)) $("task-form").requestSubmit();
});
$("new-task").addEventListener("click", () => { selectChat(null); $("prompt").value = ""; $("prompt").focus(); });
$("trash-open").addEventListener("click", () => {
  ++selectionVersion;
  view = "trash";
  selectedChat = null;
  turns = [];
  setDrawer(false);
  $("sidebar").classList.remove("mobile-open");
  sessionStorage.removeItem("zeno_chat");
  render();
  $("conversation").scrollTop = 0;
});
$("active-task").addEventListener("click", () => selectChat(state.current.chat_id));
$("mobile-menu").addEventListener("click", () => $("sidebar").classList.toggle("mobile-open"));
$("computer-toggle").addEventListener("click", () => setDrawer(!drawerOpen));
$("computer-close").addEventListener("click", () => setDrawer(false));
$("practice").addEventListener("click", async () => {
  try {
    await post("/api/reset-fixture", {});
    $("prompt").value = 'In the practice form, type "Hello from Zeno" into Your note and click Save note. Confirm the saved receipt.';
    $("prompt").focus();
  } catch (error) { toast(error.message); }
});
async function control(command, answer = "") {
  if (!state?.current) return;
  try { await post(`/api/tasks/${state.current.id}/control`, {command, answer}); await refreshState(); }
  catch (error) { toast(error.message); }
}
$("pause").addEventListener("click", () => control(state.current.status === "paused" ? "resume" : "pause"));
$("stop").addEventListener("click", () => control("stop"));
$("chat-stop").addEventListener("click", () => control("stop"));
$("approve").addEventListener("click", () => control("answer", $("reply").value.trim() || "approve"));
$("deny").addEventListener("click", () => control("answer", "deny"));
async function manual(action) {
  try { await post("/api/manual", action); await refreshScreen(); }
  catch (error) { toast(error.message); }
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
$("manual-form").addEventListener("submit", event => {
  event.preventDefault();
  const value = $("manual-text").value;
  if (value) { manual({action:"type", text:value}); $("manual-text").value = ""; }
});

function renderMemory(data) {
  $("memory-enabled").checked = data.enabled;
  $("memory-indicator").textContent = data.enabled ? "On" : "Off";
  $("memory-list").replaceChildren();
  if (!data.preferences.length) $("memory-list").append(node("p", "No saved preferences yet."));
  for (const preference of data.preferences) {
    const row = node("div", undefined, "memory-item");
    const copy = node("div");
    copy.append(node("strong", preference.key.replaceAll("_", " ")), node("p", preference.value));
    const edit = node("button", "Edit", "button secondary");
    edit.type = "button";
    edit.addEventListener("click", () => { $("memory-key").value = preference.key; $("memory-value").value = preference.value; $("memory-value").focus(); });
    const remove = node("button", "Remove", "button stop");
    remove.type = "button";
    remove.addEventListener("click", async () => {
      try { renderMemory(await (await api(`/api/memory/${encodeURIComponent(preference.key)}`, {method:"DELETE"})).json()); }
      catch (error) { toast(error.message); }
    });
    row.append(copy, edit, remove);
    $("memory-list").append(row);
  }
}
$("memory-open").addEventListener("click", async () => {
  $("sidebar").classList.remove("mobile-open");
  try { renderMemory(await (await api("/api/memory")).json()); $("memory-dialog").showModal(); }
  catch (error) { toast(error.message); }
});
$("memory-close").addEventListener("click", () => $("memory-dialog").close());
$("memory-enabled").addEventListener("change", async () => {
  try { renderMemory(await post("/api/memory", {enabled:$("memory-enabled").checked}, "PATCH")); }
  catch (error) { toast(error.message); }
});
$("memory-form").addEventListener("submit", async event => {
  event.preventDefault();
  try {
    await post("/api/memory", {key:$("memory-key").value.trim().toLowerCase(), value:$("memory-value").value}, "PUT");
    $("memory-form").reset();
    renderMemory(await (await api("/api/memory")).json());
  } catch (error) { toast(error.message); }
});
refreshState();
setInterval(refreshState, 1000);
setInterval(refreshScreen, 1200);
