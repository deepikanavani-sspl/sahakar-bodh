"use strict";
// Chat behaviour: POST /chat with {message, memory}, reply shown as plain text.
const chat = document.getElementById("chat");
const scroller = document.getElementById("scroller");
const box = document.getElementById("q");
const send = document.getElementById("send");
const form = document.getElementById("form");
// Chat memory for this tab only (gone on refresh). The server writes and signs it; the page only hands it back.
let memory = "";
// A random id for this visit, so the usage log can group one conversation.
const visitId = (crypto.randomUUID ? crypto.randomUUID() : String(Date.now()) + Math.random().toString(16).slice(2));
// The tag on a shared link: add ?src=<name> to each link you share, e.g. ?src=pune-dccb
const source = new URLSearchParams(location.search).get("src") || "";

function add(text, who) {
  const row = document.createElement("div");
  row.className = "row " + who;
  if (who === "bot") {
    const av = document.createElement("div");
    av.className = "av";
    const img = document.createElement("img");
    img.alt = "";
    img.addEventListener("error", () => { img.style.visibility = "hidden"; });
    img.src = "/logo";
    av.appendChild(img);
    row.appendChild(av);
  }
  const msg = document.createElement("div");
  msg.className = "msg";
  if (text === null) {
    const dots = document.createElement("span");  // typing indicator
    dots.className = "dots";
    dots.append(document.createElement("i"), document.createElement("i"), document.createElement("i"));
    msg.appendChild(dots);
  } else {
    msg.textContent = text;  // plain text, never HTML
  }
  row.appendChild(msg);
  chat.appendChild(row);
  scroller.scrollTop = scroller.scrollHeight;
  return row;
}

function grow() {
  box.style.removeProperty("height");
  box.style.height = Math.min(box.scrollHeight, 140) + "px";
  form.classList.toggle("ready", box.value.trim() !== "");
}

async function ask(e, preset) {
  if (e) e.preventDefault();
  const question = (preset || box.value).trim().slice(0, 2000);
  if (!question || send.disabled) return;
  box.value = "";
  grow();
  send.disabled = true;
  add(question, "user");
  const wait = add(null, "bot");
  let reply;
  try {
    const res = await fetch("/chat", {
      method: "POST",
      headers: { "Content-Type": "application/json", "X-CSRF-Token": Session.csrf },
      body: JSON.stringify({
        message: question, memory: memory, visit_id: visitId, source: source,
        page_url: location.href, referrer: document.referrer, language: navigator.language
      })
    });
    const data = await res.json();
    if (res.status === 401) { Session.leave(data.login); return; }
    reply = data.reply;
    if (data.memory) memory = data.memory;
    Session.update(res);
  } catch {
    reply = "Sorry, I couldn't reach the server. Please try again.";
  }
  wait.remove();
  add(reply, "bot");
  send.disabled = false;
  box.focus();
}

form.addEventListener("submit", ask);
box.addEventListener("input", grow);
box.addEventListener("keydown", e => {
  // Enter sends, Shift+Enter adds a line; no send while an Indian-language keyboard is still composing a word
  if (e.key === "Enter" && !e.shiftKey && !e.isComposing) ask(e);
});
document.querySelectorAll(".chip").forEach(c =>
  c.addEventListener("click", () => ask(null, c.dataset.q || c.textContent.trim())));
