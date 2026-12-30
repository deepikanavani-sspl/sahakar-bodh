"""Protection that applies to every page: allowed address, security headers, forged requests, rate limits."""
import collections
import hmac
import logging
import threading
import time

from flask import abort, jsonify, redirect, render_template, request
from werkzeug.exceptions import HTTPException

import config
import sessions

log = logging.getLogger("saarthi")

CSP = "; ".join((
    "default-src 'none'", "script-src 'self'", "style-src 'self'", "font-src 'self'", "img-src 'self'",
    "connect-src 'self'", "form-action 'self'", "base-uri 'none'", "frame-ancestors 'none'",
))
HEADERS = {
    "Content-Security-Policy": CSP,
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Referrer-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=(), payment=(), usb=()",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Cross-Origin-Resource-Policy": "same-origin",
    "Cross-Origin-Embedder-Policy": "require-corp",
}
MESSAGES = {
    400: "That request could not be understood.",
    403: "That request was not allowed. Please refresh the page and try again.",
    404: "This page does not exist.",
    405: "That action is not available here.",
    413: "That message is too long.",
    415: "That request could not be understood.",
    429: "Too many requests. Please wait a minute and try again.",
    503: "The service is not available right now. Please try again in a minute.",
}


class RateLimiter:
    """Counts requests in the last minute, per key. Kept in memory, so the limit is per Cloud Run instance."""

    def __init__(self):
        self._hits, self._lock = {}, threading.Lock()

    def allow(self, key, limit, window=60):
        now = time.monotonic()
        with self._lock:
            if len(self._hits) > 5000:  # forget quiet keys so memory cannot grow without end
                self._hits = {k: v for k, v in self._hits.items() if v and now - v[-1] < window}
            hits = self._hits.setdefault(key, collections.deque())
            while hits and now - hits[0] >= window:
                hits.popleft()
            if len(hits) >= limit:
                return False
            hits.append(now)
            return True


limiter = RateLimiter()


def wants_json():
    return request.path == "/chat" or request.path.startswith("/session/")


def check_same_site(user):
    """Stop another website from sending requests in a signed-in user's name."""
    origin = request.headers.get("Origin")
    if origin is not None and origin.lower() != config.BASE_URL.lower():
        abort(403)
    if request.headers.get("Sec-Fetch-Site", "same-origin") != "same-origin":
        abort(403)
    token = request.headers.get("X-CSRF-Token") or request.form.get("csrf_token", "")
    if not hmac.compare_digest(token.encode(), user["csrf"].encode()):
        abort(403)


def check_address():
    """Runs before every request."""
    if request.path == "/health":
        return None
    missing = config.problems()
    if missing:  # fail closed: without its settings the app serves nothing
        log.error("Setup not finished. Check these settings: %s", ", ".join(missing))
        abort(503)
    # A proxy in front may replace Host and pass the visitor's address in X-Forwarded-Host.
    if config.HOST not in (request.host.lower(), request.headers.get("X-Forwarded-Host", "").lower()):
        # Someone opened the direct run.app link. Login works on one address only, so send them there.
        if request.method in ("GET", "HEAD"):
            return redirect(config.BASE_URL + "/", 302)
        abort(400)
    return None


def add_headers(resp):
    """Runs after every request."""
    for name, value in HEADERS.items():
        resp.headers[name] = value
    if config.BASE_URL.startswith("https://"):
        resp.headers["Strict-Transport-Security"] = "max-age=31536000"
    if resp.status_code == 200 and (request.path.startswith("/static/") or request.path == "/logo"):
        resp.headers["Cache-Control"] = "public, max-age=86400"
    else:  # nothing personal stays in the browser's cache, so Back after logout shows nothing
        resp.headers["Cache-Control"] = "no-cache, no-store, must-revalidate"
        resp.headers["Pragma"] = "no-cache"
    return resp


def show_error(error):
    """One plain message for every problem. The detail goes to the logs, never to the browser."""
    if isinstance(error, HTTPException):
        code = error.code or 500
    elif isinstance(error, sessions.StoreError):
        log.error("Session store problem: %s", error)
        code = 503
    else:
        log.error("Unexpected error", exc_info=error)
        code = 500
    text = MESSAGES.get(code, "Something went wrong. Please try again in a minute.")
    if wants_json():
        return jsonify(reply=text), code
    return render_template("error.html", code=code, text=text), code


def init(app):
    app.before_request(check_address)
    app.after_request(add_headers)
    app.register_error_handler(Exception, show_error)
