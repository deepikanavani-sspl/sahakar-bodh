"""A stand-in for Google, for demos and tests on your own computer. NEVER deploy this folder.

It copies the shape of the Google services the app uses (sign-in, Gemini, RAG Engine, Cloud Storage,
BigQuery), so the real app code runs end to end without a Google Cloud project.
"""
import base64
import datetime
import hashlib
import json
import re
import secrets
import time
from pathlib import Path
from urllib.parse import urlencode

from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import NameOID
from flask import Flask, jsonify, redirect, render_template_string, request
from google.auth import crypt, jwt

ROOT = Path(__file__).parent.parent
ACCOUNTS = {  # email: (hosted domain Google would report, email verified)
    "asha.demo@sahakarsarathi.co.in": ("sahakarsarathi.co.in", True),
    "vikram.demo@sahakarsarathi.co.in": ("sahakarsarathi.co.in", True),
    "outsider.demo@gmail.com": (None, True),
    "personal.demo@sahakarsarathi.co.in": (None, True),  # a personal account made with a work address
    "partner.demo@example.org": ("example.org", True),
    "main.domain@sahakarsarathi.co.in": ("gcp.sahakarsarathi.co.in", True),  # managed under the GCP organisation
    "cloud.admin@gcp.sahakarsarathi.co.in": ("gcp.sahakarsarathi.co.in", True),
}
CLIENT_ID, CLIENT_SECRET = "demo-client-id", "demo-client-secret"


def new_key():
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    name = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "demo")])
    now = datetime.datetime.now(datetime.timezone.utc)
    cert = (x509.CertificateBuilder().subject_name(name).issuer_name(name).public_key(key.public_key())
            .serial_number(1).not_valid_before(now - datetime.timedelta(days=1))
            .not_valid_after(now + datetime.timedelta(days=30)).sign(key, hashes.SHA256()))
    pem = key.private_bytes(serialization.Encoding.PEM, serialization.PrivateFormat.TraditionalOpenSSL,
                            serialization.NoEncryption())
    return crypt.RSASigner.from_string(pem, "demo-key"), cert.public_bytes(serialization.Encoding.PEM).decode()


signer, certificate = new_key()
wrong_signer, _ = new_key()
codes, sessions, overrides = {}, {}, {}
tables = {"chat_log": [], "user_activity": []}
schemas = {t: {c["name"]: c for c in json.loads((ROOT / "bigquery" / f"{t}.schema.json").read_text())} for t in tables}
gemini_requests = []
app = Flask(__name__)

PICK = """<!doctype html><title>Pretend Google sign-in</title><style>body{font:16px system-ui;background:#eef1f5;margin:0;display:grid;
place-items:center;min-height:100vh}main{background:#fff;padding:32px;border-radius:16px;width:440px}b.t{display:block;background:#ffe9a8;
padding:10px 14px;border-radius:8px;margin-bottom:18px}button{display:block;width:100%;text-align:left;font:inherit;padding:13px 14px;margin:8px 0;
border:1px solid #cfd6df;border-radius:10px;background:#fff;cursor:pointer}button:hover{background:#f3f6fa}small{color:#5a6472;display:block}</style>
<main><b class=t>DEMO: this page stands in for Google. It is not Google.</b><h2>Choose an account</h2>
{% for email, (hd, _) in accounts.items() if ".demo@" in email %}<form method=post action="/pick"><input type=hidden name=email value="{{ email }}">
{% for k, v in args.items() %}<input type=hidden name="{{ k }}" value="{{ v }}">{% endfor %}
<button>{{ email }}<small>{{ "Workspace account of " + hd if hd else "Personal Google account" }}</small></button></form>{% endfor %}</main>"""


# ------------------------------------------------------------ sign-in
@app.get("/o/oauth2/v2/auth")
def auth_page():
    assert request.args["client_id"] == CLIENT_ID and request.args["response_type"] == "code"
    assert request.args["code_challenge_method"] == "S256"
    return render_template_string(PICK, accounts=ACCOUNTS, args=request.args)


def issue_code(email, args):
    code = "4/" + secrets.token_urlsafe(24)
    codes[code] = {"email": email, **{k: args[k] for k in ("nonce", "code_challenge", "redirect_uri")}}
    return code


@app.post("/pick")
def pick():
    code = issue_code(request.form["email"], request.form)
    return redirect(request.form["redirect_uri"] + "?" + urlencode({
        "state": request.form["state"], "code": code,
        "scope": "email profile openid https://www.googleapis.com/auth/userinfo.email", "authuser": "0"}))


@app.post("/token")
def token():
    f, grant = request.form, codes.pop(request.form.get("code"), None)
    challenge = base64.urlsafe_b64encode(hashlib.sha256(f.get("code_verifier", "").encode()).digest()).rstrip(b"=").decode()
    if (not grant or f["client_id"] != CLIENT_ID or f["client_secret"] != CLIENT_SECRET
            or f["redirect_uri"] != grant["redirect_uri"] or challenge != grant["code_challenge"]):
        return jsonify(error="invalid_grant"), 400
    hd, verified = ACCOUNTS.get(grant["email"], (None, False))
    now = int(time.time())
    claims = {"iss": "https://accounts.google.com", "aud": CLIENT_ID, "email": grant["email"], "email_verified": verified,
              "sub": str(int(hashlib.sha256(grant["email"].encode()).hexdigest()[:16], 16)), "nonce": grant["nonce"],
              "iat": now, "exp": now + 3600, **({"hd": hd} if hd else {})}
    claims.update(overrides.get("claims", {}))
    return jsonify(id_token=jwt.encode(overrides.get("signer", signer), claims).decode(), access_token="demo", expires_in=3599)


@app.get("/certs")
def certs():
    return jsonify({"demo-key": certificate})


# ------------------------------------------------------------ Cloud Storage (login sessions)
generation = iter(range(1_700_000_000_000_001, 1_800_000_000_000_000))


def bucket_problem(bucket):
    if overrides.get("bucket_down"):
        return "backendError", 503
    if bucket != "demo-sessions":
        return "The specified bucket does not exist.", 404
    return None


@app.post("/upload/storage/v1/b/<bucket>/o")
def upload(bucket):
    name, must = request.args["name"], int(request.args["ifGenerationMatch"])
    assert request.args["uploadType"] == "media"
    if bucket_problem(bucket):
        return bucket_problem(bucket)
    if must != sessions.get(name, {"generation": 0})["generation"]:
        return "conditionNotMet", 412
    sessions[name] = {"generation": next(generation), "body": request.get_data(as_text=True)}
    return jsonify(name=name, generation=str(sessions[name]["generation"]))


@app.get("/download/storage/v1/b/<bucket>/o/<path:name>")
@app.delete("/storage/v1/b/<bucket>/o/<path:name>")
def stored_file(bucket, name):
    if bucket_problem(bucket):
        return bucket_problem(bucket)
    if name not in sessions:
        return f"No such object: {bucket}/{name}", 404
    if request.method == "DELETE":
        del sessions[name]
        return "", 204
    assert request.args["alt"] == "media"
    return sessions[name]["body"], 200, {"Content-Type": "application/json", "X-Goog-Generation": str(sessions[name]["generation"])}


# ------------------------------------------------------------ BigQuery
@app.post("/bigquery/v2/projects/<p>/datasets/<d>/tables/<t>/insertAll")
def insert_all(p, d, t):
    errors = []
    for i, row in enumerate(r["json"] for r in request.get_json()["rows"]):
        unknown = set(row) - set(schemas[t])  # stricter than BigQuery here, to catch a forgotten column
        missing = [n for n, c in schemas[t].items() if c.get("mode") == "REQUIRED" and row.get(n) in (None, "")]
        kinds = {"INTEGER": int, "STRING": str, "TIMESTAMP": str, "DATETIME": str}
        wrong = [n for n, v in row.items() if n in schemas[t] and not isinstance(
            v, list if schemas[t][n].get("mode") == "REPEATED" else kinds[schemas[t][n]["type"]])]
        if unknown or missing or wrong:
            errors.append({"index": i, "errors": [{"unknown": sorted(unknown), "missing": missing, "wrong_type": wrong}]})
        else:
            tables[t].append(row)
    return jsonify({"insertErrors": errors} if errors else {})


@app.get("/tables")
def show_tables():
    return render_template_string("""<!doctype html><title>What BigQuery receives</title><style>body{font:15px system-ui;margin:28px;background:#f6f8fb}
    b.t{background:#ffe9a8;padding:8px 14px;border-radius:8px}h2{margin:26px 0 8px;font-size:20px}table{border-collapse:collapse;background:#fff;width:100%}
    td,th{border:1px solid #d6dde6;padding:8px 10px;text-align:left;vertical-align:top;font-size:14px}th{background:#e8eef6}</style>
    <b class=t>DEMO: the rows the app sent to BigQuery, newest first</b>
    {% for t, cols in shown.items() %}<h2>{{ t }}</h2><table><tr>{% for c in cols %}<th>{{ c }}{% endfor %}</tr>
    {% for r in tables[t]|reverse %}<tr>{% for c in cols %}<td>{{ (r[c] ~ "")[:150] }}{% endfor %}</tr>{% endfor %}</table>{% endfor %}""",
        tables=tables, shown={"user_activity": ["event_time_ist", "user_email", "event_type", "detail"],
                              "chat_log": ["created_at_ist", "user_email", "question", "outcome", "sources", "total_tokens"]})


# ------------------------------------------------------------ Vertex AI
@app.get("/v1/projects/<p>/locations/<l>/ragCorpora")
def corpora(p, l):
    return jsonify(ragCorpora=[{"name": f"projects/{p}/locations/{l}/ragCorpora/1", "displayName": "saarthi-all"}])


@app.post("/v1/projects/<p>/locations/<path:rest>")
def vertex(p, rest):
    body = request.get_json()
    if rest.endswith(":retrieveContexts"):
        return jsonify(contexts={"contexts": [{"sourceDisplayName": "Demo document.pdf", "text": "Demo passage.", "score": 0.2}]})
    gemini_requests.append(body)
    if overrides.get("gemini_down"):
        return jsonify(error="unavailable"), 503
    question = body["contents"][0]["parts"][0]["text"]
    if body["generationConfig"].get("responseMimeType"):
        asked = re.search(r"New question:\n(.*)", question, re.S).group(1)
        text = json.dumps({"summary": "Demo summary of the chat so far.", "query": asked})
    else:
        text = ("This is a sample answer from the demo. On Google Cloud, Gemini answers here from your "
                "knowledge base, exactly as it does today.")
        time.sleep(overrides.get("delay", 0))
    return jsonify(candidates=[{"content": {"parts": [{"text": text}]}}],
                   usageMetadata={"promptTokenCount": 420, "candidatesTokenCount": 60, "totalTokenCount": 480})
