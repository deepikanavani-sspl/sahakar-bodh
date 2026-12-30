"""Where signed-in sessions are kept.

The browser holds only a random cookie. The session itself is a small file in a Cloud Storage bucket,
so logging out really ends it: the file is deleted and a copied cookie stops working everywhere.
The bucket's own CMEK key encrypts the files; the app needs no access to the key.
The file's name is a hash of the cookie, so reading the bucket does not reveal live cookies.
"""
import datetime
import json
import threading
from urllib.parse import quote

import config
import gcp

TIMES = ("created_at", "last_seen", "expire_at")


class StoreError(Exception):
    """The session bucket could not be reached. Nobody is let in while this lasts."""


class MemoryStore:
    """For a laptop only: sessions vanish when the program stops."""

    def __init__(self):
        self._data, self._lock = {}, threading.Lock()

    def create(self, sid, record):
        with self._lock:
            self._data[sid] = dict(record)

    def get(self, sid):
        with self._lock:
            found = self._data.get(sid)
            return dict(found) if found else None

    def touch(self, sid, record, when):
        with self._lock:
            if sid in self._data:
                self._data[sid]["last_seen"] = when

    def delete(self, sid):
        """True if this call removed the session, False if it was already gone."""
        with self._lock:
            return self._data.pop(sid, None) is not None


class BucketStore:
    """One file per session in gs://SESSION_BUCKET/sessions/."""

    def _call(self, method, path, params=None, data=None):
        """The reply, or None when the file is gone or was changed by another request."""
        try:
            session, _ = gcp.google()
            resp = session.request(method, f"{gcp.STORAGE_URL}{path}", params=params, data=data, timeout=10,
                                   headers={"Content-Type": "application/json"} if data else None)
        except Exception as e:
            raise StoreError(f"Session bucket not reachable: {e}") from e
        if resp.status_code == 412 or (resp.status_code == 404 and "bucket does not exist" not in resp.text):
            return None
        if resp.status_code >= 400:
            raise StoreError(f"Session bucket said {resp.status_code}: {resp.text[:300]}")
        return resp

    @staticmethod
    def _file(sid):
        return f"/storage/v1/b/{config.SESSION_BUCKET}/o/{quote(f'sessions/{sid}', safe='')}"

    def _save(self, sid, record, generation):
        """Write the file only if it is still the version we read (0 = it must not exist yet)."""
        plain = {k: v.isoformat() if k in TIMES else v for k, v in record.items() if k not in ("generation", "sid")}
        return self._call("POST", f"/upload/storage/v1/b/{config.SESSION_BUCKET}/o",
                          {"uploadType": "media", "name": f"sessions/{sid}", "ifGenerationMatch": generation},
                          json.dumps(plain))

    def create(self, sid, record):
        if self._save(sid, record, 0) is None:
            raise StoreError("The session was not saved")

    def get(self, sid):
        resp = self._call("GET", "/download" + self._file(sid), {"alt": "media"})
        if resp is None:
            return None
        record = resp.json()
        for key in TIMES:
            record[key] = datetime.datetime.fromisoformat(record[key])
        record["generation"] = resp.headers.get("X-Goog-Generation", "")
        return record

    def touch(self, sid, record, when):
        # The version check means a late "still active" can never bring back a session that was logged out.
        if record.get("generation"):
            self._save(sid, {**record, "last_seen": when}, record["generation"])

    def delete(self, sid):
        """True if this call removed the session, False if it was already gone."""
        return self._call("DELETE", self._file(sid)) is not None


store = BucketStore() if config.SESSION_BUCKET else MemoryStore()
