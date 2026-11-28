/* npchat frontend — vanilla JS, no build step.
   Talks to the FastAPI backend: REST /rooms* + /identity, WebSocket /ws/<room>. */
"use strict";

const $ = (sel) => document.querySelector(sel);

const STORAGE_KEY = "npchat.sender";

const state = {
  rooms: [],
  room: "general",
  sender: "",
  messages: [],          // current room, sorted by ts
  ws: null,
  wsRoom: null,          // room the open socket is bound to
  wsSender: null,        // sender the open socket was opened with
  wsReady: false,
  reconnectTimer: null,
  reconnectDelay: 500,
  members: null,
  historyLen: 0,
};

/* ---------------- helpers ---------------- */
function esc(s) {
  return String(s).replace(/[&<>"']/g, (c) =>
    ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[c]));
}

function hueOf(s) {
  let h = 0;
  for (let i = 0; i < s.length; i++) h = (h * 31 + s.charCodeAt(i)) % 360;
  return h;
}

function initials(s) {
  const parts = s.trim().split(/\s+/).filter(Boolean);
  if (!parts.length) return "?";
  if (parts.length === 1) return parts[0].slice(0, 2).toUpperCase();
  return (parts[0][0] + parts[parts.length - 1][0]).toUpperCase();
}

function fmtTime(ts) {
  const d = new Date(ts * 1000);
  return d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" });
}

function shortFp(fp) { return fp ? fp.slice(0, 10) + "…" + fp.slice(-6) : "—"; }

async function api(path, opts = {}) {
  const res = await fetch(path, {
    headers: { "Content-Type": "application/json" },
    ...opts,
  });
  if (!res.ok) throw new Error(`${res.status} ${res.statusText}`);
  return res.json();
}

function isAtBottom(el) { return el.scrollHeight - el.scrollTop - el.clientHeight < 80; }

/* ---------------- connection status ---------------- */
function setConn(s) {
  const el = $("#conn");
  el.dataset.state = s;
  $("#conn-label").textContent =
    s === "live" ? "live" : s === "reconnecting" ? "reconnecting…" : "connecting…";
  $("#room-sub").textContent = roomSubText();
}

function roomSubText() {
  const bits = [];
  bits.push(state.wsReady ? "connected" : "not connected");
  if (state.members != null) bits.push(`${state.members} member${state.members === 1 ? "" : "s"}`);
  if (state.historyLen) bits.push(`${state.historyLen} message${state.historyLen === 1 ? "" : "s"}`);
  return bits.join(" · ");
}

/* ---------------- rooms ---------------- */
async function loadRooms() {
  try {
    const { rooms } = await api("/rooms");
    state.rooms = rooms || [];
    renderRooms();
  } catch (e) { /* backend not ready; retry shortly */ setTimeout(loadRooms, 1500); }
}

function renderRooms() {
  const nav = $("#rooms");
  nav.innerHTML = "";
  state.rooms.forEach((r, i) => {
    const b = document.createElement("button");
    b.className = "room";
    b.setAttribute("role", "listitem");
    b.style.animationDelay = `${i * 0.03}s`;
    if (r === state.room) b.setAttribute("aria-current", "true");
    b.innerHTML = `<span class="room-name">${esc(r)}</span>`;
    b.addEventListener("click", () => selectRoom(r));
    nav.appendChild(b);
  });
  $("#room-count").textContent = String(state.rooms.length);
}

async function selectRoom(room) {
  room = room.trim();
  if (!room) return;
  state.room = room;
  state.messages = [];
  state.members = null;
  state.historyLen = 0;
  $("#room-title").textContent = room;
  $("#input").placeholder = `Message #${room}`;
  document.title = `#${room} · npchat`;
  renderRooms();
  renderMessages();
  closeMobileSidebar();

  // make sure the room exists, then pull member info
  try { await api(`/rooms/${encodeURIComponent(room)}/join`, { method: "POST" }); } catch {}
  refreshRoomInfo();
  connect();
}

async function refreshRoomInfo() {
  try {
    const info = await api(`/rooms/${encodeURIComponent(state.room)}`);
    state.members = (info.members || []).length;
    state.historyLen = info.messages || 0;
    $("#room-sub").textContent = roomSubText();
  } catch {}
}

async function createRoom(name) {
  name = name.trim().replace(/^#/, "");
  if (!name) return;
  try { await api(`/rooms/${encodeURIComponent(name)}/join`, { method: "POST" }); } catch {}
  await loadRooms();
  await selectRoom(name);
}

/* ---------------- messages ---------------- */
function addMessage(msg, { history = false } = {}) {
  if (!msg || msg.type !== "message" || !msg.text) return;
  if (msg.room && msg.room !== state.room) return;
  // de-dup by id (local echo + mesh echo + history overlap)
  if (msg.id && state.messages.some((m) => m.id === msg.id)) return;

  const el = $("#messages");
  const stick = isAtBottom(el);

  state.messages.push(msg);
  state.messages.sort((a, b) => (a.ts || 0) - (b.ts || 0));
  renderMessages(history);
  if (stick) scrollToBottom(el);

  const e = $("#empty"); if (e) e.remove();
  refreshRoomInfo();
}

function renderMessages(justAddedHistory = false) {
  const el = $("#messages");
  const stick = isAtBottom(el) || el.childElementCount === 0;
  el.innerHTML = "";

  if (!state.messages.length) {
    const empty = document.createElement("div");
    empty.className = "empty"; empty.id = "empty";
    empty.innerHTML = `<div class="empty-glyph" aria-hidden="true">✦</div>
      <p>No messages yet. Say hello — it’s relayed across the mesh.</p>`;
    el.appendChild(empty);
    return;
  }

  let prevSender = null;
  let prevTs = 0;
  state.messages.forEach((m, i) => {
    const sender = m.sender || "anonymous";
    const hue = hueOf(sender);
    const grouped = sender === prevSender && (m.ts - prevTs) < 300 && prevSender !== null;
    const self = sender === state.sender;

    const node = document.createElement("div");
    node.className = `msg${grouped ? " grouped" : ""}${self ? " self" : ""}`;
    node.style.setProperty("--hue", hue);
    if (justAddedHistory) node.style.animationDelay = `${Math.min(i * 0.02, 0.4)}s`;

    const meta = grouped ? "" :
      `<div class="msg-meta"><span class="msg-sender">${esc(sender)}</span>
         <span class="msg-time">${fmtTime(m.ts || Date.now() / 1000)}</span></div>`;

    node.innerHTML = `
      <div class="msg-avatar" aria-hidden="true">${esc(initials(sender))}</div>
      <div class="msg-body">${meta}<div class="msg-bubble">${esc(m.text)}</div></div>`;
    el.appendChild(node);

    prevSender = sender;
    prevTs = m.ts || 0;
  });

  if (stick) scrollToBottom(el);
}

function scrollToBottom(el) { el.scrollTop = el.scrollHeight; }

/* ---------------- websocket ---------------- */
function wsUrl(room, sender) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  return `${proto}//${location.host}/ws/${encodeURIComponent(room)}?sender=${encodeURIComponent(sender)}`;
}

function closeWs() {
  if (state.reconnectTimer) { clearTimeout(state.reconnectTimer); state.reconnectTimer = null; }
  if (state.ws) {
    state.ws.onopen = state.ws.onclose = state.ws.onerror = state.ws.onmessage = null;
    try { state.ws.close(); } catch {}
    state.ws = null;
  }
  state.wsReady = false;
}

function connect() {
  closeWs();
  const room = state.room;
  const sender = state.sender;
  const ws = new WebSocket(wsUrl(room, sender));
  state.ws = ws; state.wsRoom = room; state.wsSender = sender;
  setConn("connecting");

  ws.onopen = () => { state.wsReady = true; state.reconnectDelay = 500; setConn("live"); };
  ws.onmessage = (ev) => {
    let frame; try { frame = JSON.parse(ev.data); } catch { return; }
    if (frame.type === "history") addMessage(frame.message, { history: true });
    else if (frame.type === "message") addMessage(frame);
  };
  ws.onerror = () => { try { ws.close(); } catch {} };
  ws.onclose = () => {
    if (state.ws !== ws) return;            // superseded by a newer socket
    state.wsReady = false; setConn("reconnecting");
    state.reconnectTimer = setTimeout(() => { if (state.wsRoom === room) connect(); }, state.reconnectDelay);
    state.reconnectDelay = Math.min(state.reconnectDelay * 1.6, 5000);
  };
}

function sendMessage(text) {
  text = text.replace(/\s+$/,"");
  if (!text) return;
  if (state.ws && state.wsReady) {
    state.ws.send(JSON.stringify({ sender: state.sender, text }));
  } else {
    // REST fallback when the socket isn't ready
    api(`/rooms/${encodeURIComponent(state.room)}/messages`,
        { method: "POST", body: JSON.stringify({ sender: state.sender, text }) }).catch(() => {});
  }
}

/* ---------------- identity / mesh ---------------- */
function loadSender() {
  let s = localStorage.getItem(STORAGE_KEY);
  if (!s) {
    s = "guest-" + Math.random().toString(36).slice(2, 6);
    localStorage.setItem(STORAGE_KEY, s);
  }
  state.sender = s;
  $("#sender").value = s;
}

function setSender(name) {
  name = (name || "").trim() || "anonymous";
  if (name === state.sender) return;
  state.sender = name;
  localStorage.setItem(STORAGE_KEY, name);
  // sender is part of the WS query string -> reconnect, re-render self tint
  renderMessages();
  connect();
}

async function loadIdentity() {
  try {
    const id = await api("/identity");
    $("#mesh-fp").textContent = shortFp(id.fingerprint);
    $("#mesh-fp").title = id.fingerprint || "";
    $("#mesh-addr").textContent = id.address || "—";
    $("#mesh-addr").title = id.address || "";
    $("#mesh-routes").textContent = String(id.route_count ?? 0);
    const dot = $("#mesh-dot");
    dot.dataset.on = String(!!id.fingerprint);
    $("#mesh-label").textContent = id.joined_mesh ? "mesh linked" : "node live";
  } catch {
    $("#mesh-label").textContent = "offline";
    $("#mesh-dot").dataset.on = "false";
  }
}

/* ---------------- mobile ---------------- */
function closeMobileSidebar() { $("#app-root")?.classList.remove("sidebar-open"); }

/* ---------------- wire up ---------------- */
function init() {
  // app root for mobile drawer
  document.querySelector(".app").id = "app-root";

  loadSender();

  $("#sender").addEventListener("change", (e) => setSender(e.target.value));
  $("#sender").addEventListener("keydown", (e) => { if (e.key === "Enter") { e.target.blur(); } });

  $("#new-room").addEventListener("submit", (e) => {
    e.preventDefault();
    const input = $("#new-room-name");
    createRoom(input.value); input.value = "";
  });

  const composer = $("#composer");
  const input = $("#input");
  composer.addEventListener("submit", (e) => { e.preventDefault(); sendMessage(input.value); input.value = ""; autoGrow(); });
  input.addEventListener("keydown", (e) => {
    if (e.key === "Enter" && !e.shiftKey) { e.preventDefault(); sendMessage(input.value); input.value = ""; autoGrow(); }
  });
  input.addEventListener("input", autoGrow);
  function autoGrow() { input.style.height = "auto"; input.style.height = Math.min(input.scrollHeight, 160) + "px"; }

  $("#menu-toggle").addEventListener("click", () => {
    const app = $("#app-root");
    const open = app.classList.toggle("sidebar-open");
    $("#menu-toggle").setAttribute("aria-expanded", String(open));
  });

  // initial
  renderMessages();
  loadRooms().then(() => {
    // ensure 'general' exists in the list
    if (!state.rooms.includes(state.room)) return;
  });
  selectRoom(state.room);
  loadIdentity();
  setInterval(loadIdentity, 8000);

  // staggered page-load reveal fallback for non-supporting browsers
  document.documentElement.classList.add("ready");
}

if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", init);
else init();
