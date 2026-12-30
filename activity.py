"""Usage logs in BigQuery: chat_log (one row per question) and user_activity (one row per event)."""
import datetime
import hashlib
import hmac
import json
import logging
import os
import re
import uuid

from flask import request

import config
import gcp

BQ_DATASET = os.environ.get("BQ_DATASET", "sahakar_bodh_logs")
BQ_TABLE = os.environ.get("BQ_TABLE", "chat_log")  # empty switches question logging off
BQ_ACTIVITY_TABLE = os.environ.get("BQ_ACTIVITY_TABLE", "user_activity")  # empty switches event logging off
IST = datetime.timezone(datetime.timedelta(hours=5, minutes=30))  # India Standard Time

log = logging.getLogger("saarthi")


def now_pair():
    """The time now, as UTC for BigQuery and as India time for easy reading."""
    now = datetime.datetime.now(datetime.timezone.utc)
    return now.isoformat(), now.astimezone(IST).strftime("%Y-%m-%dT%H:%M:%S")


def client_ip():
    """The visitor's address as added by Google. Entries further left can be faked by the visitor."""
    hops = [p.strip() for p in request.headers.get("X-Forwarded-For", "").split(",") if p.strip()]
    if len(hops) >= config.PROXY_HOPS:
        return hops[-config.PROXY_HOPS]
    return request.remote_addr or ""


def ip_hash():
    """A one-way keyed hash, so repeat visitors can be counted without storing the raw IP."""
    key = os.environ.get("IP_SALT") or config.SESSION_SECRET
    return hmac.new(key.encode(), client_ip().encode(), hashlib.sha256).hexdigest()[:16]


def clean(value, limit, pattern=r"[^A-Za-z0-9_.\-]"):
    """Keep only plain characters from a value the browser sent."""
    return re.sub(pattern, "", str(value or ""))[:limit]


def device():
    """Details of the device and place, the same in both tables."""
    h = request.headers
    return {
        "ip_hash": ip_hash(),
        "country": h.get("X-Client-Geo-Country", "")[:100],  # filled only behind a Google load balancer
        "region": h.get("X-Client-Geo-Region", "")[:100],
        "city": h.get("X-Client-Geo-City", "")[:100],
        "user_agent": h.get("User-Agent", "")[:300],
    }


def save_row(row, table, insert_id):
    """Add one row to BigQuery. A failure is logged and never reaches the user."""
    if not table:
        return
    try:
        session, project = gcp.google()
        url = (f"{gcp.BIGQUERY_URL}/bigquery/v2/projects/{project}"
               f"/datasets/{BQ_DATASET}/tables/{table}/insertAll")
        # ignoreUnknownValues: a missing new column loses that column, not the whole row.
        body = {"ignoreUnknownValues": True, "rows": [{"insertId": insert_id, "json": row}]}
        resp = session.post(url, json=body, timeout=10)
        errors = resp.json().get("insertErrors") if resp.ok else None
        if resp.status_code >= 400 or errors:
            detail = json.dumps(errors) if errors else resp.text
            log.error("BigQuery log failed %s: %s", resp.status_code, detail[:400])
    except Exception as e:
        log.error("BigQuery log failed: %s", e)


def event(event_type, user=None, detail=""):
    """Record what a user did: login_success, logout, session_timeout and so on (list in the README)."""
    user = user or {}
    at, at_ist = now_pair()
    row = {
        "event_id": str(uuid.uuid4()),
        "event_time": at,
        "event_time_ist": at_ist,
        "event_type": event_type,
        "user_email": user.get("email", ""),
        "user_id": user.get("sub", ""),
        "login_id": user.get("login_id", ""),
        "detail": str(detail)[:300],
        **device(),
    }
    # Also in Cloud Logging, as a second trace. No email there: only BigQuery, with your key, holds who it was.
    log.info("ACTIVITY %s", json.dumps({k: row[k] for k in ("event_type", "login_id", "detail")}))
    save_row(row, BQ_ACTIVITY_TABLE, row["event_id"])
