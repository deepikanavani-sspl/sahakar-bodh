"""One signed-in connection to Google Cloud, shared by the bot, the sessions and the logs."""
import os
import threading

VERTEX_URL = "https://{location}-aiplatform.googleapis.com"
STORAGE_URL = "https://storage.googleapis.com"
BIGQUERY_URL = "https://bigquery.googleapis.com"

_lock = threading.Lock()
_session = None
_project = None


def google():
    """Sign in once with the Cloud Run service account (or your gcloud login locally)."""
    global _session, _project
    with _lock:
        if _session is None:
            import google.auth
            from google.auth.transport.requests import AuthorizedSession

            creds, found_project = google.auth.default(
                scopes=["https://www.googleapis.com/auth/cloud-platform"]
            )
            _project = os.environ.get("GOOGLE_CLOUD_PROJECT") or found_project
            if not _project:
                raise RuntimeError("Set the GOOGLE_CLOUD_PROJECT environment variable.")
            _session = AuthorizedSession(creds)
    return _session, _project
