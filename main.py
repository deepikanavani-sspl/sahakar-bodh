"""Sahakar Saarthi Assistant: a small chat web app for Cloud Run.

For each question it:
  1. Refuses money/transaction questions and long numbers straight away (no AI call).
  2. Asks Gemini to turn the question (plus recent chat) into one English search query.
  3. Searches your RAG Engine corpus in Mumbai for matching passages.
  4. Asks Gemini to answer from those passages only, following guardrails.txt.

Everything runs in asia-south1 (Mumbai). Nothing talks to Google at start-up,
so the server always starts and listens on $PORT, even if a setting is wrong.
Problems show up as a message in the chat and a line in the Cloud Run logs.
"""
import logging
import os
import re
import threading
from pathlib import Path

from flask import Flask, jsonify, request, send_file

# ---------------------------------------------------------------- settings
LOCATION = "asia-south1"  # Mumbai. Fixed on purpose: never "global".
MODEL = os.environ.get("MODEL", "gemini-3.5-flash")  # a Gemini Flash model listed for Mumbai
CORPUS = os.environ.get("CORPUS", "saarthi-all")  # RAG Engine corpus name (or full resource name)
TOP_K = int(os.environ.get("TOP_K", "10"))  # how many passages to fetch per question
MAX_MESSAGES = 10  # chat memory: last 5 questions + 5 answers
MAX_CHARS = 1500  # earlier messages are cut to this length

HERE = Path(__file__).parent
GUARDRAILS = (HERE / "guardrails.txt").read_text(encoding="utf-8")

MONEY_REPLY = (
    "I can share general information only. I can't help with payments, transfers, "
    "balances, prices, fees or rates. For commercial or financial details, please contact SSPL directly."
)
PERSONAL_REPLY = (
    "Please don't share account numbers, Aadhaar, phone numbers, OTPs or other personal details here. "
    "I'm an information assistant and can't look up or act on any account."
)
ERROR_REPLY = "Sorry, something went wrong on my side. Please try again in a minute."

# Quick checks that run before any AI call.
MONEY_WORDS = re.compile(
    r"₹|\brs\.?\s?\d|\brupees?\b|\binr\b|\btransfer\b|\bwithdraw\w*|\bfees?\b"
    r"|(?<!in )\bcharges?\b|\bprices?\b|\bpricing\b|\bhow much\b|\bcosts?\b|\bquotation\b"
    r"|\binterest rates?\b|\bmy (account|balance)\b"
    r"|पैसे|रुपये|रुपए|शुल्क|कीमत|ब्याज|ट्रांसफर|भुगतान",
    re.IGNORECASE,
)
PERSONAL_NUMBER = re.compile(r"\d{7,}|\b\d{4}\s\d{4}\s\d{4}\b")  # account no., phone, Aadhaar

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
log = logging.getLogger("saarthi")
app = Flask(__name__)


# ---------------------------------------------------------------- Google calls
_lock = threading.Lock()
_session = None
_project = None
_corpus_name = None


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


def call(method, path, body=None):
    """Call the Vertex AI REST API in Mumbai and return the JSON reply."""
    session, project = google()
    url = f"https://{LOCATION}-aiplatform.googleapis.com/v1/projects/{project}/locations/{LOCATION}{path}"
    resp = session.request(method, url, json=body, timeout=90)
    if resp.status_code >= 400:
        raise RuntimeError(f"Vertex AI said {resp.status_code} for {path}: {resp.text[:400]}")
    return resp.json()


def corpus_name():
    """Turn a corpus name like 'saarthi-all' into its full resource name (looked up once)."""
    global _corpus_name
    if _corpus_name:
        return _corpus_name
    if CORPUS.startswith("projects/"):
        _corpus_name = CORPUS
        return _corpus_name
    found, token = [], ""
    while True:
        data = call("GET", f"/ragCorpora?pageSize=100&pageToken={token}")
        for c in data.get("ragCorpora", []):
            found.append(c.get("displayName"))
            if c.get("displayName") == CORPUS:
                _corpus_name = c["name"]
                return _corpus_name
        token = data.get("nextPageToken")
        if not token:
            break
    raise RuntimeError(f"No RAG corpus named '{CORPUS}' in {LOCATION}. Corpora found: {found}")


def gemini(system, contents):
    """Ask Gemini once and return its text."""
    config = {"maxOutputTokens": 4096}
    if MODEL.startswith("gemini-2"):
        config["temperature"] = 0.2  # newer Gemini models work best at their default
    # Keep thinking (and its token cost) as low as the model allows.
    if MODEL.startswith("gemini-2.5"):
        config["thinkingConfig"] = {"thinkingBudget": 0}  # 2.5 Flash / Flash-Lite: thinking fully off
    elif MODEL.startswith("gemini-3"):
        config["thinkingConfig"] = {"thinkingLevel": "MINIMAL"}  # 3.x: lowest level; cannot be fully off
    body = {
        "systemInstruction": {"parts": [{"text": system}]},
        "contents": contents,
        "generationConfig": config,
    }
    data = call("POST", f"/publishers/google/models/{MODEL}:generateContent", body)
    usage = data.get("usageMetadata") or {}
    log.info("tokens: input=%s output=%s thinking=%s", usage.get("promptTokenCount"),
             usage.get("candidatesTokenCount"), usage.get("thoughtsTokenCount", 0))
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()


def search(query):
    """Find the passages in the corpus that best match an English query."""
    body = {
        "vertexRagStore": {"ragResources": [{"ragCorpus": corpus_name()}]},
        "query": {"text": query, "ragRetrievalConfig": {"topK": TOP_K}},
    }
    data = call("POST", ":retrieveContexts", body)
    passages = []
    for c in (data.get("contexts") or {}).get("contexts", []):
        source = c.get("sourceDisplayName") or c.get("sourceUri", "").rsplit("/", 1)[-1]
        passages.append((source or "document", c.get("text", "")))
    return passages


# ---------------------------------------------------------------- the bot
def tidy_history(history):
    """Keep the last few messages from the browser, in the shape Gemini expects."""
    contents = []
    for m in (history or [])[-MAX_MESSAGES:]:
        role = "model" if m.get("role") == "assistant" else "user"
        text = str(m.get("text", ""))[:MAX_CHARS].strip()
        if not text:
            continue
        if contents and contents[-1]["role"] == role:  # Gemini wants user/model turns to alternate
            contents[-1]["parts"][0]["text"] += "\n" + text
        else:
            contents.append({"role": role, "parts": [{"text": text}]})
    while contents and contents[0]["role"] != "user":
        contents.pop(0)
    return contents


def answer(question, history):
    if PERSONAL_NUMBER.search(question):
        return PERSONAL_REPLY, "blocked-personal"
    if MONEY_WORDS.search(question):
        return MONEY_REPLY, "blocked-money"

    past = tidy_history(history)
    if past and past[-1]["role"] == "user":  # an unanswered question; fold it into this one
        past.pop()

    # Step 2: one English search query, so Hindi or Marathi questions still find English documents
    transcript = "\n".join(f"{c['role']}: {c['parts'][0]['text']}" for c in past)
    query = gemini(
        "You turn a chat into a document search query. Write ONE short, complete search query "
        "in English for the user's latest question, filling in anything a follow-up leaves out "
        "from the earlier chat. Output only the query.",
        [{"role": "user", "parts": [{"text": f"Earlier chat:\n{transcript or '(none)'}\n\nLatest question:\n{question}"}]}],
    ) or question

    # Step 3: search the corpus
    passages = search(query)
    docs = "\n\n".join(f"[Document: {name}]\n{text}" for name, text in passages)

    # Step 4: answer from the passages only
    system = GUARDRAILS + "\n\nDOCUMENTS (the only source for SSPL, regulatory and compliance facts):\n" + (
        docs or "No matching documents were found."
    )
    reply = gemini(system, past + [{"role": "user", "parts": [{"text": question}]}])
    return reply or ERROR_REPLY, "answered" if passages else "not-found"


# ---------------------------------------------------------------- web routes
@app.get("/")
def home():
    return send_file(HERE / "index.html")


@app.get("/logo")
def logo():
    # Put the official SSPL logo next to main.py as logo.png (or logo.svg / logo.jpg).
    for name in ("logo.png", "logo.svg", "logo.jpg", "logo.jpeg", "logo.webp"):
        if (HERE / name).exists():
            return send_file(HERE / name)
    return "", 404  # the page then shows an "SSPL" badge instead


@app.get("/healthz")
def healthz():
    return "ok"


@app.post("/chat")
def chat():
    data = request.get_json(silent=True) or {}
    question = str(data.get("message", "")).strip()[:2000]
    if not question:
        return jsonify(reply="Please type a question.")
    try:
        reply, outcome = answer(question, data.get("history"))
    except Exception as e:  # show a friendly message, keep the detail in the logs
        log.error("Could not answer: %s", e)
        return jsonify(reply=ERROR_REPLY)
    log.info("outcome=%s question_chars=%d", outcome, len(question))
    return jsonify(reply=reply)


if __name__ == "__main__":  # local run: python main.py
    app.run(host="0.0.0.0", port=int(os.environ.get("PORT", "8080")))
