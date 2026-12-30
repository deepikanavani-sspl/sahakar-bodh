"""Log in with Google, session timeout and logout.

Login uses Google's OpenID Connect "authorization code" flow with state, nonce and PKCE:
  /login          our landing page
  /auth/google    sends the browser to Google
  /auth/callback  Google sends it back; we check who it is and start a session
  /logout         deletes the session on the server and in the browser
"""
import base64
import datetime
import functools
import hashlib
import hmac
import logging
import re
import secrets
import uuid
from urllib.parse import urlencode

import requests
from flask import Blueprint, abort, g, jsonify, make_response, redirect, render_template, request
from google.auth.transport.requests import Request as GoogleRequest
from google.oauth2 import id_token
from itsdangerous import BadData, URLSafeTimedSerializer

import activity
import config
import security
from sessions import store

GOOGLE_AUTH_URL = "https://accounts.google.com/o/oauth2/v2/auth"
# The scanner sees "token" and suspects a password; this is Google's public address.
GOOGLE_TOKEN_URL = "https://oauth2.googleapis.com/token"  # nosec B105
GOOGLE_CERTS_URL = "https://www.googleapis.com/oauth2/v1/certs"
GOOGLE_ISSUERS = ("https://accounts.google.com", "accounts.google.com")

# The __Host- prefix makes the browser refuse the cookie unless it is https-only and for this exact address.
PREFIX = "" if config.IS_LOCAL else "__Host-"
SESSION_COOKIE = PREFIX + "bodh_login"
FLOW_COOKIE = PREFIX + "bodh_flow"
FLOW_SECONDS = 600  # ten minutes to finish signing in at Google

IDLE = datetime.timedelta(minutes=config.IDLE_MINUTES)
LONGEST = datetime.timedelta(hours=config.MAX_HOURS)
TOUCH_EVERY = min(datetime.timedelta(seconds=20), IDLE / 10)  # write "still active" at most this often

NOTICES = {  # the only messages the login page can show
    "logout": ("ok", "You are logged out."),
    "timeout": ("info", "You were logged out because there was no activity for a while."),
    "expired": ("info", "Your session reached its time limit. Please log in again."),
    "denied": ("bad", "This account cannot be used here. Please choose your work account."),
    "cancelled": ("info", "Login was cancelled."),
    "failed": ("bad", "Login did not finish. Please try again."),
}

log = logging.getLogger("saarthi")
bp = Blueprint("auth", __name__)
signer = URLSafeTimedSerializer(config.SESSION_SECRET or secrets.token_hex(32), salt="login-flow")


def utcnow():
    return datetime.datetime.now(datetime.timezone.utc)


# ---------------------------------------------------------------- sessions
def _sid(token):
    return hashlib.sha256(token.encode()).hexdigest()


def account_allowed(email):
    return email.rpartition("@")[2] in config.ALLOWED_DOMAINS and email not in config.BLOCKED_USERS


def _why_ended(user, now):
    """The reason this session is over, or None while it is good."""
    if not account_allowed(user["email"]):
        return "access_removed", "denied"
    if now >= user["expire_at"]:
        return "session_expired", "expired"
    if now >= user["last_seen"] + IDLE:
        return "session_timeout", "timeout"
    return None


def current_user(active=True):
    """The signed-in user, or None. `active` counts this request as activity."""
    token = request.cookies.get(SESSION_COOKIE, "")
    if not token or len(token) > 100:
        return None
    sid = _sid(token)
    user = store.get(sid)
    if not user:
        return None
    now = utcnow()
    ended = _why_ended(user, now)
    if ended:
        event_type, g.ended = ended
        if store.delete(sid):  # only the request that really removed it writes the log row
            last = user["last_seen"].astimezone(activity.IST).strftime("%H:%M:%S")
            activity.event(event_type, user, f"last active at {last} India time")
        return None
    if active and now - user["last_seen"] >= TOUCH_EVERY:
        store.touch(sid, user, now)
        user["last_seen"] = now
    user["sid"] = sid
    return user


def with_time_left(resp, user):
    """Tell the page how many seconds are left: until the idle timeout, until the overall limit."""
    now = utcnow()
    ends = (user["last_seen"] + IDLE, user["expire_at"])
    resp.headers["Session-Left"] = ",".join(str(max(0, int((end - now).total_seconds()))) for end in ends)
    return resp


def login_required(active=True, page=False):
    """Allow a route only for a signed-in user, who is then in g.user."""
    def wrap(view):
        @functools.wraps(view)
        def inner(*args, **kwargs):
            g.user = current_user(active)
            if g.user:
                return view(*args, **kwargs)
            reason = g.get("ended", "")
            if page:
                query = {k: v for k, v in (("reason", reason), ("src", source_tag())) if v}
                resp = go("/login" + ("?" + urlencode(query) if query else ""))
            else:
                resp = jsonify(login="/login?reason=" + (reason or "timeout"))
                resp.status_code = 401
            return drop_cookie(resp, SESSION_COOKIE)
        return inner
    return wrap


def set_cookie(resp, name, value, seconds):
    # Lax, not Strict: the browser must send it when Google brings the user back.
    resp.set_cookie(name, value, max_age=int(seconds), path="/", secure=not config.IS_LOCAL,
                    httponly=True, samesite="Lax")
    return resp


def drop_cookie(resp, name):
    if name in request.cookies:
        resp.set_cookie(name, "", max_age=0, expires=0, path="/", secure=not config.IS_LOCAL,
                        httponly=True, samesite="Lax")
    return resp


def source_tag():
    """The ?src= tag on a shared link, kept through the login. A tag with odd characters is ignored whole."""
    tag = request.args.get("src", "")
    return tag if re.fullmatch(r"[A-Za-z0-9_.\-]{1,100}", tag) else ""


def go(url):
    """A redirect with an empty body, so nothing is written twice in the response."""
    resp = redirect(url, 303)
    resp.set_data(b"")
    return resp


# ---------------------------------------------------------------- login
@bp.get("/login")
def login():
    if current_user(active=False):
        return go("/")
    notice = NOTICES.get(request.args.get("reason") or g.get("ended", ""))
    domains = " or ".join(sorted(config.ALLOWED_DOMAINS))
    page = render_template("login.html", notice=notice, domains=domains, src=source_tag(),
                           logged_out=request.args.get("reason") == "logout")
    return drop_cookie(make_response(page), SESSION_COOKIE)


@bp.get("/auth/google")
def start():
    if not security.limiter.allow("login:" + activity.client_ip(), config.LOGINS_PER_MINUTE):
        activity.event("rate_limited", detail="login")
        abort(429)
    flow = {"state": secrets.token_urlsafe(32), "nonce": secrets.token_urlsafe(32),
            "verifier": secrets.token_urlsafe(64), "src": source_tag()}
    challenge = base64.urlsafe_b64encode(hashlib.sha256(flow["verifier"].encode()).digest()).rstrip(b"=")
    query = urlencode({
        "client_id": config.CLIENT_ID,
        "redirect_uri": config.REDIRECT_URI,
        "response_type": "code",
        "scope": "openid email",  # no name or photo: the app does not need them
        "state": flow["state"],
        "nonce": flow["nonce"],
        "code_challenge": challenge.decode(),
        "code_challenge_method": "S256",
        "prompt": "select_account",  # always ask which account, so logout is not undone by one click
        # Only a hint for Google's account list. The real check is in read_identity().
        "hd": next(iter(config.ALLOWED_DOMAINS)) if len(config.ALLOWED_DOMAINS) == 1 else "*",
    })
    return set_cookie(go(f"{GOOGLE_AUTH_URL}?{query}"), FLOW_COOKIE, signer.dumps(flow), FLOW_SECONDS)


class LoginRefused(Exception):
    """A real Google account that is not allowed in."""


def read_identity(token, nonce):
    """Check Google's signed answer and return (email, user id). Raises if anything is off."""
    claims = id_token.verify_token(token, GoogleRequest(), audience=config.CLIENT_ID,
                                   certs_url=GOOGLE_CERTS_URL, clock_skew_in_seconds=10)
    if claims.get("iss") not in GOOGLE_ISSUERS:
        raise ValueError("wrong issuer")
    if not hmac.compare_digest(str(claims.get("nonce", "")).encode(), nonce.encode()):
        raise ValueError("wrong nonce")
    email = str(claims.get("email", "")).strip().lower()
    domain = email.rpartition("@")[2]
    if claims.get("email_verified") is not True:
        raise LoginRefused(f"email not verified, domain {domain}")
    # hd is set by Google only for accounts the organisation itself manages. A personal Google
    # account that happens to use a work address has no hd, so it is refused.
    organisation = str(claims.get("hd", "")).lower()
    if organisation not in config.ORG_DOMAINS or domain not in config.ALLOWED_DOMAINS:
        raise LoginRefused(f"email domain {domain}, " + (f"managed by {organisation}" if organisation else "personal Google account"))
    if email in config.BLOCKED_USERS:
        raise LoginRefused("user is on the blocked list")
    return email, str(claims["sub"])


def back_to_login(reason, src=""):
    return drop_cookie(go(f"/login?reason={reason}" + (f"&src={src}" if src else "")), FLOW_COOKIE)


@bp.get("/auth/callback")
def callback():
    if not security.limiter.allow("callback:" + activity.client_ip(), config.LOGINS_PER_MINUTE):
        abort(429)
    try:
        flow = signer.loads(request.cookies.get(FLOW_COOKIE, ""), max_age=FLOW_SECONDS)
    except BadData:
        return back_to_login("failed")
    if not hmac.compare_digest(request.args.get("state", "").encode(), flow["state"].encode()):
        return back_to_login("failed", flow["src"])
    if request.args.get("error"):
        return back_to_login("cancelled", flow["src"])
    try:
        answer = requests.post(GOOGLE_TOKEN_URL, timeout=15, data={
            "grant_type": "authorization_code",
            "code": request.args.get("code", ""),
            "client_id": config.CLIENT_ID,
            "client_secret": config.CLIENT_SECRET,
            "redirect_uri": config.REDIRECT_URI,
            "code_verifier": flow["verifier"],
        })
        if answer.status_code != 200:
            raise ValueError(f"Google said {answer.status_code}: {answer.text[:200]}")
        email, sub = read_identity(answer.json()["id_token"], flow["nonce"])
    except LoginRefused as e:
        activity.event("login_denied", detail=str(e))  # the domain only: an outsider's address is not ours to keep
        return back_to_login("denied", flow["src"])
    except Exception as e:
        log.error("Login failed: %s", e)
        activity.event("login_failed", detail=type(e).__name__)
        return back_to_login("failed", flow["src"])

    # A new random cookie for every login; any older session in this browser ends here.
    old = request.cookies.get(SESSION_COOKIE, "")
    if old and len(old) <= 100:
        previous = store.get(_sid(old))
        if previous and store.delete(_sid(old)):
            activity.event("logout", previous, "replaced by a new login")
    token, now = secrets.token_urlsafe(32), utcnow()
    user = {"email": email, "sub": sub, "login_id": str(uuid.uuid4()), "csrf": secrets.token_urlsafe(32),
            "created_at": now, "last_seen": now, "expire_at": now + LONGEST}
    store.create(_sid(token), user)
    activity.event("login_success", user)
    resp = go("/" + (f"?src={flow['src']}" if flow["src"] else ""))
    drop_cookie(resp, FLOW_COOKIE)
    # The cookie outlives the session a little, so the server sees the late visit and logs session_expired.
    return set_cookie(resp, SESSION_COOKIE, token, LONGEST.total_seconds() + 900)


# ---------------------------------------------------------------- logout and timeout
@bp.post("/logout")
def logout():
    user = current_user(active=False)
    if user:
        security.check_same_site(user)
        if store.delete(user["sid"]):
            activity.event("logout", user, "by the user")
    resp = go("/login?reason=" + (g.get("ended") or "logout"))
    resp.headers["Clear-Site-Data"] = '"storage"'
    return drop_cookie(resp, SESSION_COOKIE)


@bp.get("/session/status")
@login_required(active=False)
def status():
    """How long is left. Asking does not count as activity."""
    return with_time_left(make_response("", 204), g.user)


@bp.post("/session/ping")
@login_required()
def ping():
    """The page calls this while the user is typing, clicking or scrolling."""
    security.check_same_site(g.user)
    return with_time_left(make_response("", 204), g.user)
