"""All settings in one place. Each one is an environment variable on the Cloud Run service (list in the README)."""
import os
from urllib.parse import urlsplit


def env(name, default=""):
    return os.environ.get(name, default).strip()


def env_list(name, default=""):
    """A comma-separated setting, as a lower-case set."""
    return {part.strip().lower() for part in env(name, default).split(",") if part.strip()}


APP_NAME = env("APP_NAME", "Sahakar Bodh")  # change to "Cooperative GPT" to rename the page and the bot
CONTACT_EMAIL = env("CONTACT_EMAIL")  # shown on the privacy and terms pages

# ---------------------------------------------------------------- sign-in
BASE_URL = env("BASE_URL").rstrip("/")  # the one address people use: https://sahakar-bodh.sahakarconnect.com
CLIENT_ID = env("GOOGLE_CLIENT_ID")  # from Google Auth Platform > Clients
CLIENT_SECRET = env("GOOGLE_CLIENT_SECRET")  # from the same place
SESSION_SECRET = env("SESSION_SECRET")  # your own long random text; signs cookies and chat memory
ALLOWED_DOMAINS = env_list("ALLOWED_DOMAINS", "sahakarsarathi.co.in")  # what must follow the @ in the email
# Google also names the organisation that manages the account. Usually that is the same domain. It can be the
# organisation's main domain instead, so the GCP one is accepted too. The email itself must still match above.
ORG_DOMAINS = ALLOWED_DOMAINS | env_list("ORG_DOMAINS", "gcp.sahakarsarathi.co.in")
BLOCKED_USERS = env_list("BLOCKED_USERS")  # emails to lock out at once, even if already signed in

# ---------------------------------------------------------------- session timeout
IDLE_MINUTES = float(env("IDLE_MINUTES", "15"))  # signed out after this long with no activity
MAX_HOURS = float(env("MAX_HOURS", "8"))  # signed out after this long, even if active
WARN_SECONDS = int(env("WARN_SECONDS", "60"))  # warning shown this long before the timeout
SESSION_BUCKET = env("SESSION_BUCKET").removeprefix("gs://").strip("/")  # the bucket that holds login sessions

# ---------------------------------------------------------------- limits
CHATS_PER_MINUTE = int(env("CHATS_PER_MINUTE", "15"))  # per user
LOGINS_PER_MINUTE = int(env("LOGINS_PER_MINUTE", "60"))  # per network address (an office shares one)
PROXY_HOPS = int(env("PROXY_HOPS", "2"))  # 2 = behind a load balancer, 1 = direct Cloud Run link

HOST = urlsplit(BASE_URL).netloc.lower()
IS_LOCAL = urlsplit(BASE_URL).hostname in ("localhost", "127.0.0.1") and BASE_URL.startswith("http://")
REDIRECT_URI = f"{BASE_URL}/auth/callback"


def problems():
    """Settings that are missing or unsafe. While this is not empty, nobody can sign in."""
    found = [name for name, value in (
        ("BASE_URL", BASE_URL), ("GOOGLE_CLIENT_ID", CLIENT_ID), ("GOOGLE_CLIENT_SECRET", CLIENT_SECRET),
        ("SESSION_SECRET", SESSION_SECRET), ("ALLOWED_DOMAINS", ALLOWED_DOMAINS)) if not value]
    if BASE_URL and not (BASE_URL.startswith("https://") or IS_LOCAL):
        found.append("BASE_URL must start with https://")
    if SESSION_SECRET and len(SESSION_SECRET) < 32:
        found.append("SESSION_SECRET is shorter than 32 characters")
    if not SESSION_BUCKET and not IS_LOCAL:
        found.append("SESSION_BUCKET")
    return found
