"use strict";
const query = new URLSearchParams(location.search);
if (query.get("reason") === "logout" && "BroadcastChannel" in window) {
  new BroadcastChannel("bodh").postMessage("logout");  // other open tabs close their chat too
}
// Tidy the address bar, so a refresh does not repeat an old message.
if (query.has("reason")) {
  const src = query.get("src");
  history.replaceState(null, "", "/login" + (src ? "?src=" + encodeURIComponent(src) : ""));
}
