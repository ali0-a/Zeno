"use strict";
const $ = id => document.getElementById(id);
const active = new Set(["running", "paused", "awaiting_approval", "stopping"]);
const names = {running:"Working", paused:"Paused", awaiting_approval:"Your input", stopping:"Stopping…",
  completed:"Done", failed:"Needs attention", stopped:"Stopped", limit_reached:"Limit reached"};
const themeButtons = document.querySelectorAll("[data-theme-choice]");
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  document.querySelector('meta[name="theme-color"]').content = theme === "dark" ? "#142b3a" : "#adc6d0";
  themeButtons.forEach(button => button.setAttribute("aria-pressed", String(button.dataset.themeChoice === theme)));
}
themeButtons.forEach(button => button.addEventListener("click", () => {
  localStorage.setItem("zeno_theme", button.dataset.themeChoice);
  applyTheme(button.dataset.themeChoice);
}));
applyTheme(localStorage.getItem("zeno_theme") === "dark" ? "dark" : "light");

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
let answeredPendingKey = "";
const computerSeen = new Set();
const submittedJobs = new Set();
let pendingFiles = [], sending = false, recognition = null, listening = false;
const maxFileSize = 8 * 1024 * 1024;
const maxTotalSize = 20 * 1024 * 1024;
const compactSidebar = matchMedia("(max-width: 780px)");
const overlayComputer = matchMedia("(max-width: 900px)");
const appShell = document.querySelector(".app-shell");
const sidebarPanel = $("sidebar-panel");
const sidebarToggle = $("sidebar-toggle");
let desktopSidebarOpen = localStorage.getItem("zeno_sidebar_collapsed") !== "true";
let mobileSidebarOpen = false;

function renderSidebar() {
  const sidebar = $("sidebar");
  const modal = compactSidebar.matches && mobileSidebarOpen;
  const open = compactSidebar.matches ? modal : desktopSidebarOpen;
  if (!open && sidebar.contains(document.activeElement)) sidebarToggle.focus({preventScroll:true});
  sidebar.inert = !open;
  sidebarPanel.classList.toggle("sidebar-open", open);
  $("page-main").inert = modal;
  if (modal) {
    sidebarPanel.setAttribute("role", "dialog");
    sidebarPanel.setAttribute("aria-modal", "true");
    sidebarPanel.setAttribute("aria-labelledby", "sidebar-heading");
  } else {
    sidebarPanel.removeAttribute("role");
    sidebarPanel.removeAttribute("aria-modal");
    sidebarPanel.removeAttribute("aria-labelledby");
  }

  const label = modal ? "Close sidebar" : open ? "Collapse sidebar" : "Expand sidebar";
  sidebarToggle.setAttribute("aria-expanded", String(open));
  sidebarToggle.setAttribute("aria-label", label);
  sidebarToggle.title = label;
}

function setSidebarOpen(open) {
  if (compactSidebar.matches) {
    mobileSidebarOpen = open;
  } else {
    desktopSidebarOpen = open;
    localStorage.setItem("zeno_sidebar_collapsed", String(!open));
  }
  sidebarToggle.focus({preventScroll:true});
  appShell.classList.add("sidebar-motion");
  renderSidebar();
}

function closeMobileSidebar() {
  if (compactSidebar.matches && mobileSidebarOpen) setSidebarOpen(false);
}

function updateComposer() {
  const prompt = $("prompt");
  prompt.style.height = "auto";
  prompt.style.height = Math.min(prompt.scrollHeight, 176) + "px";
  const hasDraft = Boolean(prompt.value.trim() || pendingFiles.length);
  $("send").classList.toggle("hidden", !hasDraft);
  $("send").disabled = sending || Boolean(state?.current && active.has(state.current.status)) || !hasDraft;
}
function renderAttachments() {
  $("attachment-list").replaceChildren();
  for (const entry of pendingFiles) {
    const chip = node("div", undefined, "attachment-chip");
    if (entry.preview) {
      const image = node("img");
      image.src = entry.preview;
      image.alt = "";
      chip.append(image);
    } else {
      chip.append(node("span", entry.file.name.split(".").pop().slice(0, 5).toUpperCase(), "file-type"));
    }
    const label = node("span", entry.file.name, "attachment-name");
    label.title = entry.file.name;
    const remove = node("button", "×", "attachment-remove");
    remove.type = "button";
    remove.setAttribute("aria-label", "Remove " + entry.file.name);
    remove.addEventListener("click", () => {
      if (entry.preview) URL.revokeObjectURL(entry.preview);
      pendingFiles = pendingFiles.filter(item => item !== entry);
      renderAttachments();
    });
    chip.append(label, remove);
    $("attachment-list").append(chip);
  }
  updateComposer();
}
function addFiles(files) {
  if (sending) return;
  for (const file of files) {
    if (!file.size || file.size > maxFileSize) {
      toast(file.name + " must be nonempty and no larger than 8 MB.");
      continue;
    }
    if (pendingFiles.length >= 5 || pendingFiles.reduce((total, entry) => total + entry.file.size, 0) + file.size > maxTotalSize) {
      toast("Attach up to 5 files, totaling 20 MB.");
      break;
    }
    const preview = file.type.startsWith("image/") ? URL.createObjectURL(file) : null;
    pendingFiles.push({file, preview});
  }
  renderAttachments();
}
function clearDraft() {
  stopDictation();
  setAttachmentMenu(false);
  $("camera-dialog").close();
  $("prompt").value = "";
  for (const entry of pendingFiles) if (entry.preview) URL.revokeObjectURL(entry.preview);
  pendingFiles = [];
  renderAttachments();
}
function readUpload(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve({name:file.name, data:String(reader.result).split(",")[1]});
    reader.onerror = () => reject(new Error("Could not read " + file.name));
    reader.readAsDataURL(file);
  });
}
function setListening(value) {
  listening = value;
  $("dictate").classList.toggle("listening", value);
  $("dictate").setAttribute("aria-pressed", String(value));
  $("dictate").title = value ? "Stop dictation" : "Dictate message";
  $("dictate").setAttribute("aria-label", $("dictate").title);
}
function stopDictation() {
  const current = recognition;
  recognition = null;
  if (current) {
    try { current.abort(); } catch {}
  }
  setListening(false);
}
function dictate() {
  if (listening && recognition) {
    recognition.stop();
    return;
  }
  const SpeechRecognition = window.SpeechRecognition || window.webkitSpeechRecognition;
  if (!SpeechRecognition) {
    $("prompt").focus();
    const fallback = state?.platform === "win32" ? "Press Windows+H to use Windows voice typing." :
      "Use your keyboard’s dictation shortcut.";
    toast("Dictation is unavailable in this browser. " + fallback);
    return;
  }
  const current = new SpeechRecognition();
  recognition = current;
  const initial = $("prompt").value.trimEnd();
  current.lang = navigator.language || "en-US";
  current.interimResults = true;
  current.continuous = true;
  current.onstart = () => { if (recognition === current) setListening(true); };
  current.onresult = event => {
    if (recognition !== current) return;
    const words = Array.from(event.results, result => result[0].transcript).join(" ");
    $("prompt").value = (initial + (initial ? " " : "") + words).slice(0, 6000);
    updateComposer();
  };
  current.onerror = event => {
    if (recognition !== current) return;
    if (event.error !== "aborted") {
      toast(event.error === "not-allowed" ? "Allow microphone access to dictate." :
        "Dictation could not connect. Try Chrome or your keyboard’s dictation shortcut.");
    }
    stopDictation();
  };
  current.onend = () => {
    if (recognition === current) {
      recognition = null;
      setListening(false);
      $("prompt").focus();
    }
  };
  try { current.start(); setListening(true); }
  catch { stopDictation(); toast("Could not start dictation."); }
}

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
function resultNode(summary) {
  const result = node("div", undefined, "result");
  // Keep code and escaped markers literal. Insert model output only as text or a strong element.
  const tokens = /```[\s\S]*?(?:```|$)|`+[^`\r\n]*`+|\\[\\*]|(?<!\*)\*\*([^\s*](?:[^*\r\n]*[^\s*])?)\*\*(?!\*)/g;
  let cursor = 0;
  for (const match of summary.matchAll(tokens)) {
    result.append(summary.slice(cursor, match.index));
    result.append(match[1] === undefined ? match[0] : node("strong", match[1]));
    cursor = match.index + match[0].length;
  }
  result.append(summary.slice(cursor));
  return result;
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
  if (job.used_computer && (active.has(job.status) || submittedJobs.has(job.id)) && !computerSeen.has(job.id)
      && !(overlayComputer.matches && job.pending)) {
    computerSeen.add(job.id);
    setDrawer(true);
  }
}
async function selectChat(chatId) {
  if (selectedChat !== chatId || view !== "chat") clearDraft();
  const version = ++selectionVersion;
  view = "chat";
  selectedChat = chatId;
  turns = [];
  renderedThread = "";
  setDrawer(false);
  closeMobileSidebar();
  if (chatId) sessionStorage.setItem("zeno_chat", chatId);
  else sessionStorage.removeItem("zeno_chat");
  render();
  if (!chatId) return;
  try {
    const chat = await (await api(`/api/chats/${chatId}`)).json();
    if (version !== selectionVersion) return;
    turns = chat.turns || [];
    mergeCurrent();
    if (state?.current?.chat_id === chatId && active.has(state.current.status) && state.current.used_computer
        && !(overlayComputer.matches && state.current.pending)) {
      computerSeen.add(state.current.id);
      setDrawer(true);
    }
    render();
    $("conversation").scrollTop = $("conversation").scrollHeight;
  } catch (error) { toast(error.message); }
}
function renderHistory() {
  const query = $("chat-search").value.toLowerCase().trim();
  const key = JSON.stringify([state.chats, selectedChat, view, query]);
  if (key === renderedHistory) return;
  renderedHistory = key;
  $("history").replaceChildren();
  const chats = (state.chats || []).filter(chat => chat.title.toLowerCase().includes(query));
  if (!chats.length) $("history").append(node("p", query ? "No matching chats" : "No chats yet"));
  for (const chat of chats) {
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
    if (turn.attachments?.length) {
      const files = node("div", undefined, "sent-attachments");
      for (const file of turn.attachments) {
        const button = node("button", undefined, "sent-attachment");
        button.type = "button";
        if (file.kind === "image") {
          const image = node("img", undefined, "sent-image");
          image.alt = "";
          button.append(image);
          api(`/api/tasks/${turn.id}/attachments/${file.id}?preview=true`)
            .then(response => response.blob())
            .then(blob => {
              if (!image.isConnected) return;
              const url = URL.createObjectURL(blob);
              image.onload = image.onerror = () => URL.revokeObjectURL(url);
              image.src = url;
            }).catch(() => {});
        } else {
          button.append(node("span", "▤", "file-type"));
        }
        button.append(node("span", file.name, "attachment-name"));
        button.title = file.name;
        button.addEventListener("click", () => downloadAttachment(turn.id, file));
        files.append(button);
      }
      wrapper.append(files);
    }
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
    if (turn.summary) content.append(resultNode(turn.summary));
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
function renderApproval(job) {
  const pending = job?.status === "awaiting_approval" ? job.pending : null;
  $("approval").classList.toggle("hidden", !pending);
  if (!pending) {
    pendingKey = "";
    return;
  }
  const key = `${job.id}:${job.events.length}`;
  if (pendingKey !== key) {
    pendingKey = key;
    $("reply").value = "";
    $("approval-question").textContent = pending.question;
    if (drawerOpen && overlayComputer.matches) setDrawer(false);
  }
  const question = pending.kind === "question";
  const connection = pending.kind === "permission";
  const answered = answeredPendingKey === key;
  $("reply").classList.toggle("hidden", !question);
  $("reply").required = question;
  $("reply").disabled = !question || answered;
  $("approve").textContent = question ? "Send reply" : connection ? "Retry connection" : "Approve";
  $("approve").disabled = answered;
  $("deny").classList.toggle("hidden", question);
  $("deny").textContent = connection ? "Cancel task" : "Decline";
  $("deny").disabled = answered;
}
function render() {
  if (!state) return;
  const current = state.current;
  const busy = Boolean(current && active.has(current.status));
  const sameChat = current?.chat_id === selectedChat;
  const title = view === "trash" ? "Recently deleted" : ((state.chats || []).find(chat => chat.id === selectedChat)?.title || turns[0]?.prompt || "");
  $("connect").classList.add("hidden");
  $("chat-title").textContent = title;
  $("chat-title").title = title;
  $("chat-title").classList.toggle("hidden", !title);
  $("memory-indicator").textContent = state.memory_enabled ? "On" : "Off";
  $("keys-indicator").textContent = state.key_configured ? state.model_connection : "Set up";
  $("keys-setup").classList.toggle("hidden", state.key_configured);
  $("active-task").classList.toggle("hidden", !busy || sameChat);
  $("active-task").textContent = current?.pending ? "Input needed ↗" : "Task running ↗";
  const status = busy ? (sameChat ? names[current.status] : "Another chat is running") : "";
  if ($("status").textContent !== status) $("status").textContent = status;
  const emptyChat = view === "chat" && !selectedChat && !turns.length;
  document.querySelector(".task-panel").classList.toggle("empty-chat", emptyChat);
  $("task-starters").classList.toggle("hidden", !emptyChat);
  $("home-api-keys").classList.toggle("hidden", !emptyChat);
  $("home-api-keys-mask").classList.toggle("hidden", !state.key_configured);
  $("home-api-keys-status").textContent = state.key_configured
    ? state.model_connection || "API key configured"
    : "Connect a model to start using Zeno.";
  $("home-keys-open").textContent = state.key_configured ? "Manage keys" : "Set up a key";
  updateComposer();
  $("chat-stop").classList.toggle("hidden", !busy || !sameChat);
  $("chat-stop").disabled = current?.status === "stopping";
  $("practice").disabled = busy;
  $("practice").classList.toggle("hidden", (state.default_backend || state.backend) !== "browser");
  $("pause").disabled = !current || !["running", "paused"].includes(current.status);
  $("pause").textContent = current?.status === "paused" ? "▶ Resume" : "Ⅱ Pause";
  $("stop").disabled = !busy || current.status === "stopping";
  $("view-label").textContent = state.backend === "browser" ? "Browser preview · independent cursor" :
    state.backend === "remote" ? "Zeno’s computer · independent cursor" :
    state.backend === "mac_background" ? "Your Mac · independent cursor" :
    state.backend === "windows_background" ? "Your Windows PC · independent cursor" : state.computer;
  $("computer-toggle").querySelector("span").textContent = state.backend === "remote" ? "Zeno’s computer" :
    state.backend === "mac_background" ? "Your Mac" : state.backend === "windows_background" ? "Your Windows PC" :
    state.backend === "native" ? state.computer : "Computer";
  $("computer-toggle").setAttribute("aria-label", $("computer-toggle").textContent);
  if (state.dedicated_unavailable && !render.dedicatedNotice) {
    render.dedicatedNotice = true;
    toast("Zeno’s virtual desktop is offline. The isolated browser is available.");
  }
  $("steps").textContent = `${current?.steps || 0} / ${state.max_steps} steps`;
  $("browser-status").classList.toggle("hidden", !state.browser);
  if (state.browser) {
    const tabs = state.browser.tabs || [];
    $("browser-tabs").textContent = `${tabs.length} ${tabs.length === 1 ? "tab" : "tabs"}`;
    $("browser-url").textContent = state.browser.url || "";
    $("browser-url").title = state.browser.url || "";
  }
  $("screen-wrap").classList.toggle("manual", canManual());
  document.querySelectorAll(".manual-key, .manual-scroll, #manual-form button, #manual-text").forEach(el => el.disabled = !canManual());
  renderApproval(sameChat ? current : null);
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
async function downloadAttachment(taskId, file) {
  try {
    const response = await api(`/api/tasks/${taskId}/attachments/${file.id}`);
    const url = URL.createObjectURL(await response.blob());
    const link = document.createElement("a");
    link.href = url; link.download = file.name; link.click();
    setTimeout(() => URL.revokeObjectURL(url), 1000);
  } catch (error) { toast(error.message); }
}
async function refreshState() {
  if (document.hidden) return;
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
  if (document.hidden || !drawerOpen || !token || screenBusy || !$("connect").classList.contains("hidden")) return;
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
  if (sending || (!pendingFiles.length && !$("prompt").value.trim())) return;
  stopDictation();
  sending = true;
  updateComposer();
  const chatId = selectedChat, version = selectionVersion;
  const prompt = $("prompt").value;
  const files = pendingFiles.map(entry => entry.file);
  try {
    const attachments = await Promise.all(files.map(readUpload));
    const job = await post("/api/tasks", {prompt, chat_id:chatId, attachments});
    submittedJobs.add(job.id);
    state.current = job;
    if (version === selectionVersion) {
      ++selectionVersion;
      setDrawer(false);
      if (selectedChat !== job.chat_id) turns = [];
      selectedChat = job.chat_id;
      sessionStorage.setItem("zeno_chat", selectedChat);
      if (!turns.some(turn => turn.id === job.id)) turns.push(job);
      clearDraft();
    }
    render();
    await refreshState();
  } catch (error) { toast(error.message); render(); }
  finally { sending = false; updateComposer(); }
});
$("prompt").addEventListener("keydown", event => {
  if (event.key === "Enter" && !event.shiftKey && !event.isComposing) {
    event.preventDefault();
    if (!$("send").disabled) $("task-form").requestSubmit();
  }
});
$("prompt").addEventListener("input", updateComposer);
function setAttachmentMenu(open) {
  $("attachment-menu").classList.toggle("hidden", !open);
  $("attach").setAttribute("aria-expanded", String(open));
}
$("attach").addEventListener("click", () => {
  const open = $("attachment-menu").classList.contains("hidden");
  setAttachmentMenu(open);
  if (open) $("upload-file").focus();
});
$("attachment-control").addEventListener("keydown", event => {
  if (event.key !== "Escape" || $("attachment-menu").classList.contains("hidden")) return;
  event.preventDefault();
  event.stopPropagation();
  $("attach").focus();
  setAttachmentMenu(false);
});
$("attachment-control").addEventListener("focusout", event => {
  if (event.relatedTarget && !$("attachment-control").contains(event.relatedTarget)) setAttachmentMenu(false);
});
document.addEventListener("click", event => {
  if (!$("attachment-control").contains(event.target)) setAttachmentMenu(false);
});
$("upload-file").addEventListener("click", () => {
  $("attach").focus();
  setAttachmentMenu(false);
  $("file-input").click();
});

const cameraDialog = $("camera-dialog");
const cameraPreview = $("camera-preview");
const capturePhoto = $("capture-photo");
let cameraRequest = 0;

function releaseCamera() {
  cameraRequest++;
  cameraPreview.srcObject?.getTracks().forEach(track => track.stop());
  cameraPreview.srcObject = null;
  capturePhoto.disabled = true;
}
$("take-photo").addEventListener("click", async () => {
  $("attach").focus();
  setAttachmentMenu(false);
  const phoneLayout = /Android|iPhone|iPad|iPod/.test(navigator.userAgent)
    || (compactSidebar.matches && navigator.maxTouchPoints > 0);
  if (phoneLayout || matchMedia("(pointer: coarse)").matches || !navigator.mediaDevices?.getUserMedia) {
    $("photo-input").click();
    return;
  }
  releaseCamera();
  const request = cameraRequest;
  $("camera-status").textContent = "Starting camera…";
  cameraDialog.showModal();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({video:true, audio:false});
    if (request !== cameraRequest || !cameraDialog.open) {
      stream.getTracks().forEach(track => track.stop());
      return;
    }
    cameraPreview.srcObject = stream;
  } catch {
    if (request !== cameraRequest || !cameraDialog.open) return;
    cameraDialog.close();
    toast("Camera unavailable. You can upload a photo instead.");
  }
});
cameraPreview.addEventListener("canplay", () => {
  if (!cameraDialog.open || !cameraPreview.srcObject) return;
  $("camera-status").textContent = "";
  capturePhoto.disabled = false;
});
capturePhoto.addEventListener("click", () => {
  if (!cameraPreview.videoWidth) return;
  const request = cameraRequest;
  const canvas = document.createElement("canvas");
  canvas.width = cameraPreview.videoWidth;
  canvas.height = cameraPreview.videoHeight;
  canvas.getContext("2d").drawImage(cameraPreview, 0, 0);
  capturePhoto.disabled = true;
  canvas.toBlob(blob => {
    if (request !== cameraRequest || !cameraDialog.open) return;
    if (blob) {
      addFiles([new File([blob], "Photo.jpg", {type:"image/jpeg"})]);
      cameraDialog.close();
    } else {
      capturePhoto.disabled = false;
      toast("Could not capture the photo.");
    }
  }, "image/jpeg", .9);
});
$("camera-close").addEventListener("click", () => cameraDialog.close());
cameraDialog.addEventListener("close", () => { if (!cameraDialog.open) releaseCamera(); });
window.addEventListener("pagehide", () => {
  releaseCamera();
  cameraDialog.close();
});

const taskSuggestions = {
  research: [
    ["Compare note-taking apps", "Compare three note-taking apps for a small team. Cover offline use, collaboration, and pricing, with links to your sources."],
    ["Catch up on AI news", "Find three notable AI stories from the past week. Summarize each and link to its original source."],
    ["Find free coding courses", "Find three free Python courses for a complete beginner. Compare lesson length, exercises, and projects."],
    ["Explore train options", "Compare ways to travel from London to Edinburgh by train. Explain approximate journey times and where to book."],
    ["Compare small-team calendars", "Compare three shared calendar tools for a five-person team. Include scheduling, reminders, and free plan limits."],
    ["Find public-domain images", "Find three public-domain image collections for a presentation on space exploration. Link to each collection and summarize reuse rules."],
    ["Research a keyboard upgrade", "Compare three quiet wireless keyboards suitable for a shared office. Include layout, device compatibility, and sources."],
    ["Find a local-first writing app", "Find three writing apps with offline editing and plain-text export. Compare how each handles backups and sync."],
  ],
  task: [
    ["Draft a meeting agenda", "Draft a 30-minute project kickoff agenda with a goal, discussion points, decisions, and next steps."],
    ["Plan a weekend in Lisbon", "Make a two-day Lisbon itinerary with a walkable route, indoor alternatives, and a short list of things to book ahead."],
    ["Build a study schedule", "Make a seven-day study plan for learning spreadsheet basics in 30 minutes a day. Include a practice exercise for each day."],
    ["Write a project brief", "Draft a one-page brief for launching a small community newsletter. Include its audience, goals, first issue, timeline, and success measures."],
    ["Plan a backup routine", "Draft a simple checklist for backing up a personal computer. Include what to save, how often, and how to test a restore."],
    ["Create a note on my computer", "Use a text editor on my computer to create a short meeting notes template. Leave it open for me to review."],
    ["Make a packing checklist", "Make a carry-on packing checklist for a four-day work trip. Group it by clothing, electronics, and essentials."],
    ["Draft a follow-up email", "Draft a concise follow-up email after a project kickoff. Include placeholders for decisions, owners, and deadlines."],
  ],
  file: [
    ["Summarize a PDF", "Summarize the attached PDF in five bullets and cite the page numbers for key claims."],
    ["Extract meeting actions", "Extract action items from the attached meeting notes. List owners and deadlines when stated."],
    ["Review a spreadsheet", "Review the attached spreadsheet for missing values, duplicates, and unusual entries. Summarize your findings."],
    ["Explain a screenshot", "Describe the attached screenshot and walk me through the controls or information it shows."],
    ["Proofread a document", "Proofread the attached document for clarity and grammar. Group your edits by section and preserve the original tone."],
    ["Turn research into slides", "Turn the attached research into a six-slide outline with a title, supporting points, and sources for each slide."],
    ["Organize notes into a plan", "Turn the attached notes into a project plan with milestones, open questions, and next steps."],
    ["Extract details from an image", "Pull out the dates, times, and locations visible in the attached image. Flag any text you cannot read confidently."],
  ],
};
const starterButtons = document.querySelectorAll("[data-starter]");
const reduceSuggestionMotion = matchMedia("(prefers-reduced-motion: reduce)");
const suggestionFade = {duration:220, easing:"ease-in-out"};
let suggestionTimer;

function refreshTaskSuggestions() {
  starterButtons.forEach(button => {
    const options = taskSuggestions[button.dataset.starter].filter(([, prompt]) => prompt !== button.dataset.prompt);
    const [label, prompt] = options[Math.floor(Math.random() * options.length)];
    const current = button.querySelector(".starter-label > span");
    const previousLabel = current.textContent;
    const fade = button.dataset.prompt && !reduceSuggestionMotion.matches;
    current.getAnimations().forEach(animation => animation.cancel());
    current.nextElementSibling?.remove();
    current.textContent = label;
    button.dataset.prompt = prompt;
    if (fade) {
      const outgoing = node("span", previousLabel);
      outgoing.setAttribute("aria-hidden", "true");
      current.after(outgoing);
      outgoing.animate([{opacity:1}, {opacity:0}], suggestionFade).onfinish = () => outgoing.remove();
      current.animate([{opacity:0}, {opacity:1}], suggestionFade);
    }
  });
  clearInterval(suggestionTimer);
  suggestionTimer = setInterval(() => {
    if (!document.hidden && !$("task-starters").classList.contains("hidden") && !$("prompt").value.trim()
        && !pendingFiles.length && !$("starter-grid").matches(":hover, :focus-within")) {
      refreshTaskSuggestions();
    }
  }, 15000);
}

starterButtons.forEach(button => {
  const settleLabel = () => button.querySelector(".starter-label").getAnimations({subtree:true})
    .forEach(animation => animation.finish());
  button.addEventListener("pointerenter", settleLabel);
  button.addEventListener("focus", settleLabel);
  button.addEventListener("click", () => {
    const prompt = $("prompt");
    if (!prompt.value.trim()) prompt.value = button.dataset.prompt;
    prompt.focus();
    prompt.setSelectionRange(prompt.value.length, prompt.value.length);
    updateComposer();
    if (button.dataset.starter === "file" && !pendingFiles.length) $("file-input").click();
  });
});
refreshTaskSuggestions();
for (const id of ["file-input", "photo-input"]) {
  $(id).addEventListener("change", event => {
    addFiles(event.target.files);
    event.target.value = "";
  });
}
$("prompt").addEventListener("paste", event => {
  if (event.clipboardData.files.length) {
    event.preventDefault();
    addFiles(event.clipboardData.files);
  }
});
$("task-form").addEventListener("dragover", event => {
  if (event.dataTransfer.types.includes("Files")) {
    event.preventDefault();
    $("task-form").classList.add("dragging");
  }
});
$("task-form").addEventListener("dragleave", event => {
  if (!$("task-form").contains(event.relatedTarget)) $("task-form").classList.remove("dragging");
});
$("task-form").addEventListener("drop", event => {
  event.preventDefault();
  $("task-form").classList.remove("dragging");
  addFiles(event.dataTransfer.files);
});
$("dictate").addEventListener("click", dictate);
$("chat-search").addEventListener("input", () => { if (state) renderHistory(); });
function newChat() {
  clearDraft();
  selectChat(null);
  refreshTaskSuggestions();
  $("prompt").focus();
}
$("new-task").addEventListener("click", newChat);
$("home").addEventListener("click", newChat);
$("trash-open").addEventListener("click", () => {
  clearDraft();
  ++selectionVersion;
  view = "trash";
  selectedChat = null;
  turns = [];
  setDrawer(false);
  closeMobileSidebar();
  sessionStorage.removeItem("zeno_chat");
  render();
  $("conversation").scrollTop = 0;
});
$("active-task").addEventListener("click", () => selectChat(state.current.chat_id));
sidebarToggle.addEventListener("click", () => setSidebarOpen(sidebarToggle.getAttribute("aria-expanded") === "false"));
$("sidebar-scrim").addEventListener("click", closeMobileSidebar);
document.addEventListener("keydown", event => {
  const focusInSidebar = sidebarPanel.contains(document.activeElement);
  if (event.key === "Escape" && sidebarPanel.classList.contains("sidebar-open") && (mobileSidebarOpen || focusInSidebar)) {
    event.preventDefault();
    setSidebarOpen(false);
  }
});
compactSidebar.addEventListener("change", () => {
  appShell.classList.remove("sidebar-motion");
  mobileSidebarOpen = false;
  renderSidebar();
});
renderSidebar();
$("computer-toggle").addEventListener("click", () => setDrawer(!drawerOpen));
$("computer-close").addEventListener("click", () => setDrawer(false));
$("practice").addEventListener("click", async () => {
  try {
    await post("/api/reset-fixture", {});
    $("prompt").value = 'In the practice form, type "Hello from Zeno" into Your note and click Save note. Confirm the saved receipt.';
    updateComposer();
    $("prompt").focus();
  } catch (error) { toast(error.message); }
});
async function control(command, answer = "") {
  if (!state?.current) return false;
  try {
    await post(`/api/tasks/${state.current.id}/control`, {command, answer});
    await refreshState();
    return true;
  } catch (error) {
    toast(error.message);
    return false;
  }
}
async function answerApproval(answer) {
  if (!answer || !pendingKey || pendingKey === answeredPendingKey) return;
  const key = pendingKey;
  answeredPendingKey = key;
  renderApproval(state.current);
  if (!await control("answer", answer) && answeredPendingKey === key) {
    answeredPendingKey = "";
    render();
  }
}
$("pause").addEventListener("click", () => control(state.current.status === "paused" ? "resume" : "pause"));
$("stop").addEventListener("click", () => control("stop"));
$("chat-stop").addEventListener("click", () => control("stop"));
$("approval").addEventListener("submit", event => {
  event.preventDefault();
  const reply = $("reply");
  answerApproval(reply.disabled ? "approve" : reply.value.trim());
});
$("deny").addEventListener("click", () => answerApproval("deny"));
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
document.querySelectorAll(".manual-scroll").forEach(button => button.addEventListener("click", () => {
  const screen = $("screen");
  if (!canManual() || !screen.naturalWidth || !screen.naturalHeight) return;
  manual({action:"scroll", direction:button.dataset.direction,
    x:Math.floor(screen.naturalWidth / 2), y:Math.floor(screen.naturalHeight / 2)});
}));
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
  closeMobileSidebar();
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

let modelConnections = null, editingConnection = null, connectionBusy = false;

function showConnectionForm(connection = null) {
  editingConnection = connection;
  $("keys-form").reset();
  $("key-provider").value = connection?.provider || modelConnections.providers[0].id;
  $("key-name").value = connection?.name || "";
  $("key-model").value = connection?.model || modelConnections.providers[0].default_model;
  $("key-url").value = connection?.base_url || "";
  $("key-url-field").classList.toggle("hidden", $("key-provider").value !== "custom");
  $("key-url").required = $("key-provider").value === "custom";
  $("key-value").required = !connection;
  $("key-value").placeholder = connection ? "Leave blank to keep the saved key" : "Paste your provider API key";
  $("keys-form-title").textContent = connection ? "Edit connection" : "Add connection";
  $("keys-feedback").textContent = "";
  $("keys-form").classList.remove("hidden");
  $("keys-list").classList.add("hidden");
  $("keys-add").classList.add("hidden");
  $("key-provider").focus();
}
function hideConnectionForm() {
  editingConnection = null;
  $("keys-form").reset();
  $("keys-form").classList.add("hidden");
  $("keys-list").classList.remove("hidden");
  $("keys-add").classList.remove("hidden");
}
async function changeConnections(request, message) {
  if (connectionBusy) return;
  connectionBusy = true;
  $("keys-save").disabled = true;
  $("keys-feedback").textContent = "";
  try {
    renderConnections(await request());
    hideConnectionForm();
    $("keys-feedback").textContent = message;
    await refreshState();
  } catch (error) {
    $("keys-feedback").textContent = error.message;
  } finally {
    $("keys-save").disabled = false;
    connectionBusy = false;
  }
}
function connectionButton(label, handler, ariaLabel) {
  const button = node("button", label, "button secondary");
  button.type = "button";
  if (ariaLabel) button.setAttribute("aria-label", ariaLabel);
  button.addEventListener("click", handler);
  return button;
}
function renderConnections(data) {
  modelConnections = data;
  $("key-provider").replaceChildren(...data.providers.map(provider => {
    const option = node("option", provider.name);
    option.value = provider.id;
    return option;
  }));
  $("keys-list").replaceChildren(...data.connections.map(connection => {
    const selected = data.active === connection.id && connection.key_configured;
    const row = node("article", undefined, "keys-item");
    row.classList.toggle("is-active", selected);
    const copy = node("div");
    const provider = data.providers.find(item => item.id === connection.provider);
    copy.append(node("strong", connection.name), node("p", connection.model));
    const key = node("p");
    if (connection.key_configured) {
      const mask = node("span", "••••••••", "keys-mask");
      mask.setAttribute("aria-hidden", "true");
      key.append(mask, " ", node("span", "Key saved", "sr-only"), provider?.name || "");
    } else {
      key.textContent = "No key configured";
    }
    copy.append(key);
    const actions = node("div", undefined, "keys-item-actions");
    if (selected) {
      actions.append(node("span", "Active", "keys-active"));
    } else if (connection.key_configured) {
      actions.append(connectionButton("Use model", () => changeConnections(
        () => post(`/api/connections/${connection.id}/activate`, {}), "Model selected for new tasks."
      ), `Use ${connection.name}`));
    }
    if (connection.id !== "environment") {
      actions.append(connectionButton("Edit", () => showConnectionForm(connection), `Edit ${connection.name}`));
      actions.append(connectionButton("Remove", () => {
        if (window.confirm(`Remove the saved API key for ${connection.name}?`)) {
          changeConnections(async () => (await api(`/api/connections/${connection.id}`, {method:"DELETE"})).json(), "Connection removed.");
        }
      }, `Remove ${connection.name}`));
    }
    row.append(copy, actions);
    return row;
  }));
  $("keys-add").disabled = data.load_failed;
}
async function openConnections() {
  closeMobileSidebar();
  try {
    const data = await (await api("/api/connections")).json();
    renderConnections(data);
    hideConnectionForm();
    $("keys-feedback").textContent = data.load_failed ? "Zeno could not read the saved API connections." : "";
    $("keys-dialog").showModal();
    if (!data.load_failed && !data.connections.some(item => item.key_configured)) showConnectionForm();
  } catch (error) { toast(error.message); }
}
$("keys-open").addEventListener("click", openConnections);
$("keys-setup").addEventListener("click", openConnections);
$("home-keys-open").addEventListener("click", openConnections);
$("keys-close").addEventListener("click", () => $("keys-dialog").close());
$("keys-dialog").addEventListener("close", hideConnectionForm);
$("keys-add").addEventListener("click", () => showConnectionForm());
$("keys-cancel").addEventListener("click", () => {
  hideConnectionForm();
  $("keys-add").focus();
});
$("key-provider").addEventListener("change", () => {
  const provider = modelConnections.providers.find(item => item.id === $("key-provider").value);
  $("key-model").value = provider.default_model;
  $("key-url").value = "";
  $("key-value").value = "";
  $("key-value").required = !editingConnection || provider.id !== editingConnection.provider;
  $("key-url-field").classList.toggle("hidden", provider.id !== "custom");
  $("key-url").required = provider.id === "custom";
});
$("keys-form").addEventListener("submit", async event => {
  event.preventDefault();
  const id = editingConnection?.id;
  await changeConnections(() => post(id ? `/api/connections/${id}` : "/api/connections", {
    provider: $("key-provider").value,
    name: $("key-name").value,
    model: $("key-model").value,
    base_url: $("key-url").value,
    api_key: $("key-value").value
  }, id ? "PUT" : "POST"), "Connection saved.");
});

const viewport = window.visualViewport;
function fitMobileViewport() {
  if (compactSidebar.matches && viewport?.scale === 1) {
    document.documentElement.style.setProperty("--app-height", `${Math.round(viewport.height)}px`);
  } else {
    document.documentElement.style.removeProperty("--app-height");
  }
}
viewport?.addEventListener("resize", fitMobileViewport);
compactSidebar.addEventListener("change", fitMobileViewport);
fitMobileViewport();

if (window.isSecureContext && "serviceWorker" in navigator) {
  navigator.serviceWorker.register("/service-worker.js").catch(() => {});
  const inStandalone = matchMedia("(display-mode: standalone)").matches || navigator.standalone === true;
  if (!inStandalone) {
    const install = $("install-app");
    const appleMobile = /iPhone|iPad|iPod/.test(navigator.userAgent)
      || (navigator.platform === "MacIntel" && navigator.maxTouchPoints > 1);
    let installPrompt;
    if (appleMobile) install.classList.remove("hidden");
    window.addEventListener("beforeinstallprompt", event => {
      event.preventDefault();
      installPrompt = event;
      install.classList.remove("hidden");
    });
    window.addEventListener("appinstalled", () => install.classList.add("hidden"));
    install.addEventListener("click", async () => {
      closeMobileSidebar();
      if (!installPrompt) {
        toast("In Safari, open Share → Add to Home Screen and turn on Open as Web App.");
        return;
      }
      const prompt = installPrompt;
      installPrompt = null;
      install.classList.add("hidden");
      try { await prompt.prompt(); }
      catch { toast("Open the browser menu and choose Install app or Add to Home screen."); }
    });
  }
}

let workspaceClockTimer;
function updateWorkspaceClock() {
  const now = new Date();
  const clock = $("workspace-clock");
  clock.dateTime = now.toISOString();
  $("workspace-weekday").textContent = now.toLocaleDateString(undefined, {weekday:"short"});
  $("workspace-month-day").textContent = now.toLocaleDateString(undefined, {month:"short", day:"numeric"});
  $("workspace-time").textContent = now.toLocaleTimeString(undefined, {hour:"numeric", minute:"2-digit"});
  clock.classList.remove("hidden");
  clearTimeout(workspaceClockTimer);
  workspaceClockTimer = setTimeout(updateWorkspaceClock, 60000 - now.getTime() % 60000);
}

document.addEventListener("visibilitychange", () => {
  if (!document.hidden) {
    updateWorkspaceClock();
    refreshState();
    refreshScreen();
  }
});
updateWorkspaceClock();
refreshState();
setInterval(refreshState, 1000);
setInterval(refreshScreen, 1200);
