"""The real app, pointed at the stand-in for Google. For demos and tests only; NEVER deploy this folder."""
import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent.parent))
FAKE = os.environ.get("FAKE_GOOGLE", "http://127.0.0.1:9090")
for name, value in {"BASE_URL": "http://localhost:8080", "GOOGLE_CLIENT_ID": "demo-client-id",
                    "GOOGLE_CLIENT_SECRET": "demo-client-secret", "SESSION_SECRET": "demo-only-" + "x" * 40,
                    "SESSION_BUCKET": "demo-sessions", "PROXY_HOPS": "1"}.items():
    os.environ.setdefault(name, value)

import requests  # noqa: E402

import auth  # noqa: E402
import gcp  # noqa: E402

gcp.VERTEX_URL = gcp.STORAGE_URL = gcp.BIGQUERY_URL = FAKE
_plain = requests.Session()
gcp.google = lambda: (_plain, "demo-project")
auth.GOOGLE_AUTH_URL = FAKE + "/o/oauth2/v2/auth"
auth.GOOGLE_TOKEN_URL = FAKE + "/token"
auth.GOOGLE_CERTS_URL = FAKE + "/certs"

from main import app  # noqa: E402,F401
