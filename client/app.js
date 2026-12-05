// ================= 1) el settings w el variables =================
const API = window.location.origin; // 3enwan el server men el page nafsaha (mafeesh IP hardcoded)
const WS_URL = API.replace("http", "ws") + "/ws"; // bn7awel http le ws 3ashan 3enwan el WebSocket
const POLL_MS = 1000; // fel HTTP mode bnes2al el server kol 1 second
const RETRY_MS = 3000; // law message mat2akedetsh ba3d 3 sawany bneb3atha tany

let token = localStorage.getItem("token"); // el token elly etsayev ba3d el login (law mawgood)
let me = localStorage.getItem("username"); // esm el user elly 3amel login
let mode = localStorage.getItem("mode") || "ws"; // el mode el 7aly (WebSocket by default)
let ws = null; // el WebSocket connection
let reconnectTimer = null; // timer el reconnect bta3 el WebSocket
let pollTimer = null; // timer el HTTP polling
let polling = false; // 3ashan mane3melsh 2 polls f nafs el wa2t
let httpOk = false; // akher poll negeh walla la2 (y3ny e7na online fel HTTP mode)
let lastSeenId = 0; // akbar message id estalamnah (mn 3ando bnekammel ba3d el reconnect)
const seenIds = new Set(); // kol el id w el client_id elly shofnahom 3ashan mankararsh 7aga
const chats = {}; // kol chat leeh array messages (key zay "direct:ahmed" aw "group:team")
const pending = new Map(); // el messages elly ba3atnaha w lessa el server ma2akedhash
let users = []; // lestet el users
let groups = []; // lestet el groups
let onlineUsers = []; // lestet el users el online
let activeChat = null; // el chat el maftoo7 delwa2ty {type, target}
const unread = {}; // 3adad el messages el gedeeda fe kol chat
let onlineCountOverride = null; // 3adad el online law el server ba3ato ka rakam (count)

const $ = (id) => document.getElementById(id); // shortcut 3ashan nogeb element bel id bta3o

// ================= 2) helpers =================
function newClientId() { // function bt3mel id unique lekol message
  if (window.crypto && crypto.randomUUID) return crypto.randomUUID(); // law el browser by support randomUUID nesta3melha
  return Date.now().toString(36) + "-" + Math.random().toString(36).slice(2); // backup: randomUUID msh mawgooda 3ala http 3ady (bas fel https), fa ne3mel id men el wa2t + random
} // nehayet newClientId

async function api(path, method = "GET", body = null) { // function wa7da lekol el HTTP requests
  const options = { method: method, headers: { "Content-Type": "application/json" } }; // el method w enena bneb3at JSON
  if (token) options.headers["Authorization"] = "Bearer " + token; // law 3andena token neb3ato m3 el request
  if (body) options.body = JSON.stringify(body); // JSON.stringify by3mel escape lel quotes w el \ w el new lines lewa7do
  const res = await fetch(API + path, options); // neb3at el request lel server w nestana el rad
  const data = await res.json().catch(() => ({})); // n7awel el rad le JSON (law fadi nerga3 object fadi)
  if (!res.ok) throw new Error(data.detail || data.error || "Error " + res.status); // law el server rad b error nermeeh b message wad7a
  return data; // nerga3 el data
} // nehayet api

function chatKey(m) { // function bt2olly el message di tetla3 f anhy chat
  if (m.chat_type === "group") return "group:" + m.target; // group message: tetla3 fel group bas
  const other = m.sender === me ? m.target : m.sender; // direct: el chat esmo el shakhs el tany (law ana el sender yeb2a el target)
  return "direct:" + other; // keda kol 1-on-1 leeh log lewa7do w el group messages 3omraha ma tedkhol hena
} // nehayet chatKey

function nameOf(x) { // el server momken yeb3at esm string aw object
  return typeof x === "string" ? x : (x.username || x.name); // nerga3 el esm f el 7altein
} // nehayet nameOf

// ================= 3) login / register / logout =================
async function login() { // function el login
  const username = $("username").value.trim(); // nakhod el esm w nsheel el spaces
  const password = $("password").value; // nakhod el password
  const data = await api("/api/login", "POST", { username, password }); // neb3at lel server
  token = data.token; // ne7faz el token
  me = data.username || username; // ne7faz esm el user
  localStorage.setItem("token", token); // nsayev el token fel localStorage 3ashan law 3amalna refresh
  localStorage.setItem("username", me); // nsayev el esm kaman
  startChat(); // nefta7 shashet el chat
} // nehayet login

$("auth-form").addEventListener("submit", async (e) => { // lama ndoos Login
  e.preventDefault(); // nemna3 el page men el refresh
  $("auth-error").textContent = ""; // nemsa7 ay error adeem
  try { await login(); } // ne3mel login
  catch (err) { $("auth-error").textContent = err.message; } // law fe error nwarreeh
}); // nehayet event el login

$("register-btn").addEventListener("click", async () => { // lama ndoos Register
  $("auth-error").textContent = ""; // nemsa7 ay error adeem
  const username = $("username").value.trim(); // nakhod el esm
  const password = $("password").value; // nakhod el password
  if (!username || !password) { $("auth-error").textContent = "Enter username and password"; return; } // law fadyeen nwa2af
  try { // ne7awel
    await api("/api/register", "POST", { username, password }); // ne3mel register
    await login(); // w ba3daha login 3la tool
  } catch (err) { $("auth-error").textContent = err.message; } // law el esm mawgood aw ay error nwarreeh
}); // nehayet event el register

function logout() { // function el logout
  stopConnections(); // ne2fel el WebSocket w el polling
  localStorage.removeItem("token"); // nemsa7 el token
  localStorage.removeItem("username"); // nemsa7 el esm
  token = null; // nefadi el variable
  me = null; // nefadi el esm
  location.reload(); // ne3mel reload 3ashan kol el data tetmese7 w nerga3 lel login
} // nehayet logout
$("logout-btn").addEventListener("click", logout); // zorar el logout

// ================= 4) el messages elly gaya =================
function handleMessage(m) { // ay message gaya men ay protocol btegy hena
  if (!m || m.id === undefined) return; // law mesh message sa7 n3adeeha
  if (pending.has(m.client_id)) { pending.delete(m.client_id); } // de message ana ba3atha w el server akedha, fa "Sending..." temshy
  if (seenIds.has(m.id) || (m.client_id && seenIds.has(m.client_id))) { render(); return; } // shofna el id aw el client_id 2abl keda (duplicate) fa mesh hn3redha tany
  seenIds.add(m.id); // nesagel el id enena shofnah
  if (m.client_id) seenIds.add(m.client_id); // w nesagel el client_id kaman
  if (m.id > lastSeenId) lastSeenId = m.id; // nezawed lastSeenId 3ashan el sync el gay yebda2 men hena
  const key = chatKey(m); // nshoof el message tetla3 f anhy chat
  if (!chats[key]) chats[key] = []; // law el chat da gedeed ne3melo array
  chats[key].push(m); // ne7ot el message fel chat bta3ha
  chats[key].sort((a, b) => a.id - b.id); // nertebhom bel id 3ashan el tarteeb yeb2a sa7
  if (key !== currentKey()) unread[key] = (unread[key] || 0) + 1; // law el chat mesh maftoo7 nezawed 3adad el gedeed
  if (m.chat_type === "group" && !groups.some((g) => nameOf(g) === m.target)) loadGroups(); // law group gedeed mane3rfhoosh n7ammel el groups tany
  render(); // ne3mel update lel shasha
} // nehayet handleMessage

async function fetchMissed() { // bteg2eb kol el messages elly id bta3ha akbar men lastSeenId
  while (true) { // nekarrar l7ad ma nekhallas kol el pages
    const data = await api("/api/messages?last_seen=" + lastSeenId + "&limit=100"); // nes2al el server 3an el gedeed
    const list = Array.isArray(data) ? data : (data.messages || []); // el rad momken yeb2a array aw {messages: [...]}
    list.forEach(handleMessage); // kol message ne3melaha handle (el dedup by7sal gowa)
    if (list.length < 100) break; // law aqal men 100 yeb2a mafeesh pages tanya
  } // nehayet el loop
} // nehayet fetchMissed

// ================= 5) WebSocket mode =================
function connectWebSocket() { // function bteft7 el WebSocket
  clearTimeout(reconnectTimer); // nelghy ay reconnect mestanny
  if (ws) { ws.onclose = null; ws.close(); } // law fe socket adeem ne2felo men gher ma yeb3at reconnect tany
  setStatus("connecting"); // nwarry "connecting"
  ws = new WebSocket(WS_URL + "?token=" + encodeURIComponent(token)); // nefta7 connection gedeed bel token
  ws.onopen = () => { // lama yeftah
    setStatus("online"); // nwarry online
    fetchMissed().catch(() => {}); // neg2eb kol elly fatna w e7na offline (id > lastSeenId)
    resendPending(true); // neb3at tany ay message lessa mat2akedetsh
    loadUsers(); // n7ammel el users
    loadGroups(); // n7ammel el groups
  }; // nehayet onopen
  ws.onmessage = (event) => { // lama message tegy men el server
    const data = JSON.parse(event.data); // n7awelha men text le object
    if (data.type === "message") handleMessage(data); // message 3adeya
    else if (data.type === "presence") setPresence(data); // update lel online users
    else if (data.type === "error") showNote(data.detail || data.content || "Server error"); // error men el server
  }; // nehayet onmessage
  ws.onclose = () => { // lama el connection ye2fel (airplane mode, server wa2e3...)
    setStatus("offline"); // nwarry offline
    if (mode === "ws" && token) reconnectTimer = setTimeout(connectWebSocket, 2000); // ne7awel nerga3 lewa7dena ba3d 2 sawany (auto-reconnect)
  }; // nehayet onclose
} // nehayet connectWebSocket

// ================= 6) HTTP polling mode =================
function startPolling() { // function btebda2 el polling
  poll(); // awel poll 3la tool
  pollTimer = setInterval(poll, POLL_MS); // w ba3d keda kol 1 second
} // nehayet startPolling

async function poll() { // poll wa7ed: nes2al el server "fe gedeed?"
  if (polling) return; // law fe poll lessa shaghal mane3melsh wa7ed tany
  polling = true; // ne3allem en fe poll shaghal
  try { // ne7awel
    await fetchMissed(); // neg2eb el messages el gedeeda
    if (!httpOk) { httpOk = true; setStatus("online"); resendPending(true); loadUsers(); loadGroups(); } // law kona offline w rege3na: neb3at elly fadel w n7ammel el lists
  } catch (err) { // law el request fesheel (mafeesh net)
    httpOk = false; // ne3allem enena offline
    setStatus("offline"); // nwarry offline
  } // nehayet el try
  polling = false; // el poll khelset
} // nehayet poll

// ================= 7) ta8yeer el mode =================
function stopConnections() { // ne2fel kol el connections
  clearTimeout(reconnectTimer); // nelghy el reconnect
  clearInterval(pollTimer); // nwa2af el polling
  if (ws) { ws.onclose = null; ws.close(); ws = null; } // ne2fel el WebSocket men gher reconnect
  httpOk = false; // n3tebar el HTTP offline
} // nehayet stopConnections

function startConnection() { // nebda2 el connection 3ala 7asab el mode
  stopConnections(); // ne2fel ay 7aga adeema el awel
  if (mode === "ws") connectWebSocket(); // WebSocket mode
  else startPolling(); // HTTP polling mode
} // nehayet startConnection

$("mode-select").addEventListener("change", (e) => { // lama el user yghayar el mode
  mode = e.target.value; // nakhod el mode el gedeed
  localStorage.setItem("mode", mode); // nsayevo
  startConnection(); // neghayar el connection (lastSeenId w seenIds zay ma homma fa mafeesh loss wala duplicate)
}); // nehayet event el mode

function isConnected() { // hal e7na online delwa2ty?
  if (mode === "ws") return ws !== null && ws.readyState === WebSocket.OPEN; // fel WS: el socket maftoo7
  return httpOk; // fel HTTP: akher poll negeh
} // nehayet isConnected

// ================= 8) eb3at message =================
$("send-form").addEventListener("submit", (e) => { // lama ndoos Send
  e.preventDefault(); // nemna3 el refresh
  const text = $("message-input").value; // nakhod el kalam zay ma howa bel zabt (men gher trim)
  if (!text.trim() || !activeChat) return; // law fady aw mafeesh chat maftoo7 mane3melsh 7aga
  if (!isConnected()) { showNote("You are offline. Your text is kept, press Send again when online."); return; } // offline: el kalam yefdal fel box w mayetmese7sh
  const msg = { client_id: newClientId(), chat_type: activeChat.type, target: activeChat.target, content: text }; // ne3mel el message bel format el mettefe2 3aleh
  pending.set(msg.client_id, { msg: msg, lastTry: 0 }); // ne7otaha fel pending ("Sending...")
  $("message-input").value = ""; // nefadi el input
  showNote(""); // nemsa7 ay tanbeeh
  sendNow(msg.client_id); // neb3atha
  render(); // nwarreeha 3al shasha b "Sending..."
}); // nehayet event el send

async function sendNow(clientId) { // teb3at message men el pending
  const item = pending.get(clientId); // ngeeb el message
  if (!item) return; // law et2akedet khalas mafeesh 7aga
  item.lastTry = Date.now(); // nesagel emta 7awelna
  if (mode === "ws") { // fel WebSocket mode
    if (ws && ws.readyState === WebSocket.OPEN) ws.send(JSON.stringify(item.msg)); // neb3atha 3al socket (el ta2keed byegy lama el server yeb3atha tany)
  } else { // fel HTTP mode
    try { handleMessage(await api("/api/messages", "POST", item.msg)); } // POST w el rad howa el ta2keed
    catch (err) { /* mafeesh net: tefdal fel pending w ne3mel retry b nafs el client_id */ } // law fesheel n3eed ba3deen
  } // nehayet el if
} // nehayet sendNow

function resendPending(force) { // neb3at tany ay message mat2akedetsh
  for (const [id, item] of pending) { // nlef 3ala kol el pending
    if (force || Date.now() - item.lastTry > RETRY_MS) sendNow(id); // law adeema aw rege3na online neb3atha b NAFS el client_id (el server mesh hy5azenha martein)
  } // nehayet el loop
} // nehayet resendPending
setInterval(() => { if (token && isConnected()) resendPending(false); }, 1000); // kol second nshoof law fe 7aga me7tag retry

// ================= 9) users, groups, online =================
async function loadUsers() { // n7ammel el users
  try { // ne7awel
    users = await api("/api/users"); // neg2eb el lesta
    const fromList = users.filter((u) => u.online).map(nameOf); // law el server bey2olly meen online
    if (mode === "http" || fromList.length) onlineUsers = fromList; // fel HTTP mode dah el masdar el wa7eed lel online
    render(); // update lel shasha
  } catch (err) {} // law offline nseebha zay ma heya
} // nehayet loadUsers

async function loadGroups() { // n7ammel el groups
  try { groups = await api("/api/groups"); render(); } // neg2eb el groups w ne3mel update
  catch (err) {} // law offline nseebha
} // nehayet loadGroups
setInterval(() => { if (token && mode === "http") loadUsers(); }, 3000); // fel HTTP mode mafeesh presence push fa n7ammel el online kol 3 sawany

function setPresence(data) { // presence frame men el WebSocket
  if (Array.isArray(data.online)) onlineUsers = data.online; // law gaya lestet asamy nesta3melha
  onlineCountOverride = typeof data.count === "number" ? data.count : null; // nesagel el count law mawgood
  loadUsers(); // law fe user gedeed sagel n7ammel el lesta
  render(); // update
} // nehayet setPresence

$("new-group-btn").addEventListener("click", () => { // zorar "+ New" group
  const box = $("group-members"); // makan el checkboxes
  box.textContent = ""; // nefadeeh
  users.map(nameOf).filter((n) => n !== me).forEach((name) => { // lekol user gheiry
    const label = document.createElement("label"); // ne3mel label
    const cb = document.createElement("input"); // ne3mel checkbox
    cb.type = "checkbox"; // no3o checkbox
    cb.value = name; // el value hya esm el user
    label.append(cb, " " + name); // ne7ot el checkbox w el esm (as text, msh HTML)
    box.append(label, document.createElement("br")); // nezawedhom fel form
  }); // nehayet el loop
  $("group-form").classList.toggle("hidden"); // nefta7/ne2fel el form
}); // nehayet event "+ New"

$("group-form").addEventListener("submit", async (e) => { // lama ndoos Create
  e.preventDefault(); // nemna3 el refresh
  const name = $("group-name").value.trim(); // esm el group
  const members = [...document.querySelectorAll("#group-members input:checked")].map((c) => c.value); // el a3da2 elly ekhtarnahom
  if (members.length < 2) { alert("Choose at least 2 members (3 with you)"); return; } // el group lazem 3 3al a2al
  try { // ne7awel
    await api("/api/groups", "POST", { name: name, members: [me, ...members] }); // ne3mel el group 3al server
    $("group-form").classList.add("hidden"); // ne2fel el form
    $("group-name").value = ""; // nefadi el esm
    await loadGroups(); // n7ammel el groups tany
    openChat("group", name); // nefta7 el group el gedeed
  } catch (err) { alert(err.message); } // law fe error nwarreeh
}); // nehayet event Create

// ================= 10) el rasm 3al shasha =================
function currentKey() { // el key bta3 el chat el maftoo7
  return activeChat ? activeChat.type + ":" + activeChat.target : null; // zay "direct:ahmed"
} // nehayet currentKey

function openChat(type, target) { // nefta7 chat
  activeChat = { type: type, target: target }; // nesagel el chat el maftoo7
  unread[currentKey()] = 0; // nesfar el gedeed
  $("chat-title").textContent = type === "group" ? "# " + target : target; // nekteb esm el chat fo2
  $("send-form").classList.remove("hidden"); // nwarry makan el kteba
  $("empty-hint").classList.add("hidden"); // nkhaby el kalam el fady
  document.body.classList.add("chat-open"); // 3al mobile nwarry el chat badal el lists
  render(); // nersem
} // nehayet openChat

$("back-btn").addEventListener("click", () => { // zorar back (mobile)
  document.body.classList.remove("chat-open"); // nerga3 lel lists
  activeChat = null; // mafeesh chat maftoo7
  $("chat-title").textContent = "Chats"; // el 3enwan yerga3 "Chats"
  $("send-form").classList.add("hidden"); // nkhaby el input
  $("empty-hint").classList.remove("hidden"); // nwarry "Choose a user"
  render(); // nersem
}); // nehayet back

function render() { // betersem kol 7aga 3al shasha
  $("online-count").textContent = onlineCountOverride !== null ? onlineCountOverride : onlineUsers.length; // 3adad el online
  renderList("users-list", users.map(nameOf).filter((n) => n !== me), "direct"); // lestet el users (men gheiry ana)
  renderList("groups-list", groups.map(nameOf), "group"); // lestet el groups
  renderMessages(); // el messages
} // nehayet render

function renderList(listId, names, type) { // betersem lesta (users aw groups)
  const ul = $(listId); // el lesta
  ul.textContent = ""; // nefadeeha
  names.forEach((name) => { // lekol esm
    const li = document.createElement("li"); // ne3mel saf
    const key = type + ":" + name; // el key bta3 el chat
    if (key === currentKey()) li.className = "active"; // law maftoo7 nelawen
    const avatar = document.createElement("span"); // dayra soghayara feha awel 7arf men el esm
    avatar.className = "avatar" + (type === "group" ? " group" : ""); // lon mokhtalef lel groups
    avatar.textContent = type === "group" ? "#" : name.charAt(0).toUpperCase(); // "#" lel group, awel 7arf lel user
    if (type === "direct" && onlineUsers.includes(name)) avatar.classList.add("on"); // law online ne7ot no2ta khadra 3al avatar
    const label = document.createElement("span"); // el esm
    label.className = "name"; // class el esm
    label.textContent = name; // textContent 3ashan el esm mayet3amalsh ka HTML
    li.append(avatar, label); // nezawedhom
    if (unread[key]) { const b = document.createElement("span"); b.className = "badge"; b.textContent = unread[key]; li.append(b); } // 3adad el gedeed law fe
    li.addEventListener("click", () => openChat(type, name)); // lama ndoos nefta7 el chat
    ul.append(li); // nezawed el saf
  }); // nehayet el loop
} // nehayet renderList

function renderMessages() { // betersem messages el chat el maftoo7 bas
  const ul = $("messages"); // lestet el messages
  ul.textContent = ""; // nefadeeha
  const key = currentKey(); // el chat el maftoo7
  if (!key) return; // law mafeesh chat maftoo7 khalas
  (chats[key] || []).forEach((m) => ul.append(messageElement(m, false))); // el messages el mt2akeda bta3et el chat da BAS
  for (const [, item] of pending) { // el messages elly lessa btetba3at
    const m = item.msg; // el message
    if (m.chat_type + ":" + m.target === key) ul.append(messageElement({ ...m, sender: me }, true)); // law tab3a el chat da nwarreeha b "Sending..."
  } // nehayet el loop
  ul.scrollTop = ul.scrollHeight; // nenzel le akher message
} // nehayet renderMessages

function messageElement(m, isPending) { // te3mel shakl message wa7da
  const li = document.createElement("li"); // el saf
  const mine = m.sender === me; // hal ana elly ba3atha?
  li.className = "msg" + (mine ? " mine" : "") + (isPending ? " pending" : ""); // el class 3ala 7asab meen w hal pending
  if (m.chat_type === "group" && !mine) { // fel group nekteb esm el sender
    const s = document.createElement("div"); // div lel esm
    s.className = "sender"; // class el esm
    s.textContent = m.sender; // el esm b textContent
    li.append(s); // nezawedo
  } // nehayet el if
  const text = document.createElement("div"); // div el kalam
  text.className = "text"; // feeh white-space: pre-wrap
  text.textContent = m.content; // MOHEM: textContent msh innerHTML, fa el 3araby w " ' { } | \ w \n \t yetla3o zay ma ketbo bel zabt
  li.append(text); // nezawed el kalam
  const time = document.createElement("div"); // div el wa2t
  time.className = "time"; // class el wa2t
  time.textContent = isPending ? "Sending..." : formatTime(m.timestamp); // law pending "Sending..." gher keda el wa2t
  li.append(time); // nezawed el wa2t
  return li; // nerga3 el message
} // nehayet messageElement

function formatTime(ts) { // te7awel el timestamp le sa3a:de2ee2a
  const d = new Date(ts); // n7awelo le Date
  return isNaN(d) ? "" : d.toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }); // zay 14:30
} // nehayet formatTime

function setStatus(s) { // te8ayar kelmet el status fo2
  $("status").textContent = s + " · " + (mode === "ws" ? "WebSocket" : "HTTP"); // zay "online · WebSocket"
  $("status").className = s; // el lon 3ala 7asab el 7ala
} // nehayet setStatus

function showNote(text) { // tanbeeh soghayar ta7t el messages
  $("send-note").textContent = text; // nekteb el tanbeeh
} // nehayet showNote

// ================= 11) dark mode =================
function applyTheme(dark) { // tefta7 aw te2fel el dark mode
  document.body.classList.toggle("dark", dark); // ne7ot aw nsheel class dark mn el body
  document.querySelectorAll(".theme-btn").forEach((b) => { b.textContent = dark ? "\u2600" : "\u263E"; }); // el icon: shams fel dark, amar fel light
  localStorage.setItem("dark", dark ? "1" : "0"); // nsayev el ekhtyar 3ashan yefdal ba3d el refresh
} // nehayet applyTheme
applyTheme(localStorage.getItem("dark") === "1"); // awel ma el page tefta7 nerga3 el ekhtyar el adeem
document.querySelectorAll(".theme-btn").forEach((b) => b.addEventListener("click", () => applyTheme(!document.body.classList.contains("dark")))); // el zorareen (login w header) by2lebo el mode

// ================= 12) airplane mode / reconnect =================
window.addEventListener("online", () => { // el browser by2olly el net rege3 (2afalna airplane mode)
  if (!token) return; // law mesh 3amel login mafeesh 7aga
  if (mode === "ws") connectWebSocket(); // WebSocket: nefta7 connection gedeed 3la tool (msh nestanna)
  else poll(); // HTTP: poll 3la tool
}); // nehayet online event
window.addEventListener("offline", () => setStatus("offline")); // el net we2e3: nwarry offline
document.addEventListener("visibilitychange", () => { // lama nerga3 lel app men el background
  if (document.visibilityState === "visible" && token && !isConnected()) startConnection(); // law el connection we2e3 ne3melo tany
}); // nehayet visibilitychange

// ================= 13) el bedaya =================
function startChat() { // nefta7 shashet el chat
  $("auth-screen").classList.add("hidden"); // nkhaby el login
  $("chat-screen").classList.remove("hidden"); // nwarry el chat
  $("me").textContent = me; // nekteb esmy
  $("mode-select").value = mode; // el toggle 3al mode el mtsayev
  loadUsers(); // n7ammel el users
  loadGroups(); // n7ammel el groups
  startConnection(); // nebda2 el connection (w el history kolaha btegy 3ashan lastSeenId = 0)
} // nehayet startChat

if (token) startChat(); // law fe token metsayev nedkhol 3al chat 3la tool men gher login tany
