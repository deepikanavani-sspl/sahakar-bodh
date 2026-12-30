"use strict";
// Session timeout and logout in the page. The server decides; this only shows it and keeps the tabs in step.
const Session = (() => {
  const box = document.getElementById("warn");
  const text = document.getElementById("warn-text");
  const stay = document.getElementById("stay");
  const csrf = box.dataset.csrf;
  const warnAt = Number(box.dataset.warn);
  const tabs = "BroadcastChannel" in window ? new BroadcastChannel("bodh") : null;
  let idleEnd = 0, totalEnd = 0, known = false, used = false, lastPing = Date.now(), busy = false, left = false;

  // Each reply carries the seconds left: idle timeout, overall limit.
  function update(res) {
    const seconds = (res.headers.get("Session-Left") || "").split(",").map(Number);
    if (seconds.length !== 2) return;
    known = true;
    idleEnd = Date.now() + seconds[0] * 1000;
    totalEnd = Date.now() + seconds[1] * 1000;
    if (box.open && remaining() > warnAt) box.close();
  }

  function remaining() { return Math.ceil((Math.min(idleEnd, totalEnd) - Date.now()) / 1000); }

  // Hide the chat first, then go to the login page. Only our own login page is ever opened.
  function leave(to) {
    if (left) return;
    left = true;
    document.documentElement.classList.add("gone");
    if (box.open) box.close();
    document.getElementById("chat").replaceChildren();
    const reason = /^\/login\?reason=([a-z]+)$/.exec(to || "");
    location.replace("/login?reason=" + (reason ? reason[1] : "timeout"));
  }

  async function ask(path, method, always, loggedOut) {
    if (busy && !always) return;
    busy = true;
    try {
      const res = await fetch(path, { method: method, headers: { "X-CSRF-Token": csrf } });
      if (res.status === 401) leave(loggedOut ? "/login?reason=logout" : (await res.json()).login);
      else if (res.ok) update(res);
    } catch {
      if (known && remaining() <= 0) leave();  // offline past the limit: do not leave the chat on screen
    } finally {
      busy = false;
    }
  }

  function countdown() {
    const ending = totalEnd <= idleEnd;  // the overall limit cannot be extended
    stay.hidden = ending;
    text.textContent = (ending ? "Your session is reaching its time limit. You" : "For your security, you")
      + " will be logged out in " + Math.max(0, remaining()) + " seconds.";
  }

  function ping() { used = false; lastPing = Date.now(); return ask("/session/ping", "POST", true); }

  function tick() {
    if (left) return;
    if (!known) { ask("/session/status", "GET"); return; }
    const seconds = remaining();
    if (seconds <= 0) { ask("/session/status", "GET"); }
    else if (seconds <= warnAt) {
      if (box.open) countdown();
      // Another tab may have kept the session alive, so check with the server before warning.
      else ask("/session/status", "GET").then(() => {
        if (left || box.open || remaining() > warnAt) return;
        countdown();
        box.showModal();
      });
    } else if (used && Date.now() - lastPing > 30000) {
      ping();
    }
  }

  for (const name of ["pointerdown", "keydown", "touchstart", "wheel"]) {
    document.addEventListener(name, () => { if (!box.open) used = true; }, { passive: true });
  }
  stay.addEventListener("click", () => { box.close(); ping(); });
  box.addEventListener("cancel", e => e.preventDefault());  // Escape does not dismiss the warning
  // The login page announces a logout to the other tabs. Each tab checks with the server before it closes the chat.
  if (tabs) tabs.onmessage = () => ask("/session/status", "GET", true, true);
  document.addEventListener("visibilitychange", () => { if (!document.hidden && !left) ask("/session/status", "GET"); });
  window.addEventListener("pageshow", e => { if (e.persisted) location.reload(); });  // Back button after logout

  tick();
  setInterval(tick, 1000);
  return { csrf, leave, update };
})();
