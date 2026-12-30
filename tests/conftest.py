import os
import sys
import threading
from pathlib import Path

ROOT = Path(__file__).parent.parent
sys.path[:0] = [str(ROOT), str(ROOT / "demo")]
os.environ.update(FAKE_GOOGLE="http://127.0.0.1:9191", BASE_URL="https://bodh.test", LOGINS_PER_MINUTE="1000")

import pytest  # noqa: E402
from werkzeug.serving import make_server  # noqa: E402

import fake_google  # noqa: E402

threading.Thread(target=make_server("127.0.0.1", 9191, fake_google.app, threaded=True).serve_forever, daemon=True).start()

import demo_app  # noqa: E402
import security  # noqa: E402

WORK = "asha.demo@sahakarsarathi.co.in"


@pytest.fixture(autouse=True)
def fresh():
    fake_google.sessions.clear()
    fake_google.overrides.clear()
    fake_google.gemini_requests.clear()
    security.limiter._hits.clear()
    for rows in fake_google.tables.values():
        rows.clear()


@pytest.fixture
def new_browser():
    def make():
        return Browser(demo_app.app.test_client())
    return make


@pytest.fixture
def browser(new_browser):
    return new_browser()


class Browser:
    """A browser with cookies, talking to the app over https."""

    def __init__(self, client):
        self.client = client

    def get(self, path, **kw):
        return self.client.get(path, base_url=kw.pop("base_url", "https://bodh.test"), **kw)

    def post(self, path, **kw):
        return self.client.post(path, base_url="https://bodh.test", **kw)

    def begin(self, path="/auth/google"):
        from urllib.parse import parse_qsl, urlsplit
        return dict(parse_qsl(urlsplit(self.get(path).headers["Location"]).query))

    def login(self, email=WORK, path="/auth/google", **change):
        args = self.begin(path)
        code = fake_google.issue_code(email, args)
        return self.get("/auth/callback", query_string={"code": code, "state": args["state"], **change})

    def csrf(self):
        import re
        return re.search(r'data-csrf="([^"]+)"', self.get("/").text).group(1)

    def ask(self, message, csrf=None, **extra):
        return self.post("/chat", json={"message": message, **extra}, headers={"X-CSRF-Token": csrf or self.csrf()})

    def cookie(self, name):
        found = self.client.get_cookie(name, domain="bodh.test")
        return found.value if found else None


def events():
    return [r["event_type"] for r in fake_google.tables["user_activity"]]
