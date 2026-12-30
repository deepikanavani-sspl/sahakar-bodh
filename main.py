"""Sahakar Saarthi Assistant: a small chat web app for Cloud Run.

Only people signed in with an allowed Google Workspace account reach the chat (see auth.py).
For each question it:
  1. Refuses money/transaction questions and long numbers straight away (no AI call).
  2. Asks Gemini to turn the question (plus recent chat) into one English search query.
  3. Searches your RAG Engine corpus in Mumbai for matching passages.
  4. Asks Gemini to answer from those passages only, following guardrails.txt.

Everything runs in asia-south1 (Mumbai). Nothing talks to Google at start-up,
so the server always starts and listens on $PORT, even if a setting is wrong.
Problems show up as a message in the chat and a line in the Cloud Run logs.
"""
import hashlib
import json
import logging
import os
import re
import time
import uuid
from pathlib import Path

from flask import Flask, abort, g, jsonify, render_template, request, send_file
from itsdangerous import BadData, URLSafeSerializer

import activity
import auth
import config
import gcp
import security

# ---------------------------------------------------------------- settings
LOCATION = "asia-south1"  # Mumbai. Fixed on purpose: never "global".
MODEL = os.environ.get("MODEL", "gemini-3.5-flash")  # a Gemini Flash model listed for Mumbai
CORPUS = os.environ.get("CORPUS", "saarthi-all")  # RAG Engine corpus name (or full resource name)
TOP_K = int(os.environ.get("TOP_K", "10"))  # how many candidate passages to fetch from the corpus
KEEP = int(os.environ.get("KEEP", "4"))  # how many of the best passages go to Gemini (the main token cost)
RERANKER = os.environ.get("RERANKER", "semantic-ranker-default@latest")  # Vertex AI Ranking model; "" = off
MAX_PASSAGE_CHARS = int(os.environ.get("MAX_PASSAGE_CHARS", "0"))  # cut each passage to this length; 0 = never cut
MAX_SUMMARY_CHARS = 3000  # safety cap on the chat summary (normally far shorter)
MAX_LAST_CHARS = 20000  # safety cap on the last answer kept as chat memory; not a normal cut

HERE = Path(__file__).parent
GUARDRAILS = (HERE / "guardrails.txt").read_text(encoding="utf-8").replace("Sahakar Bodh", config.APP_NAME)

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
app.config["MAX_CONTENT_LENGTH"] = 256 * 1024  # a chat message is far smaller
security.init(app)
app.register_blueprint(auth.bp)


# ---------------------------------------------------------------- Google calls
_corpus_name = None


def call(method, path, body=None):
    """Call the Vertex AI REST API in Mumbai and return the JSON reply."""
    session, project = gcp.google()
    url = f"{gcp.VERTEX_URL.format(location=LOCATION)}/v1/projects/{project}/locations/{LOCATION}{path}"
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


def gemini(system, contents, usage=None, json_out=False):
    """Ask Gemini once and return its text. Adds its token counts to `usage` if given."""
    config = {"maxOutputTokens": 4096}
    if json_out:
        config["responseMimeType"] = "application/json"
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
    meta = data.get("usageMetadata") or {}
    log.info("gemini usage: input=%s output=%s thinking=%s", meta.get("promptTokenCount"),
             meta.get("candidatesTokenCount"), meta.get("thoughtsTokenCount", 0))
    if usage is not None:
        usage["input_tokens"] += meta.get("promptTokenCount") or 0
        usage["output_tokens"] += meta.get("candidatesTokenCount") or 0
        usage["thinking_tokens"] += meta.get("thoughtsTokenCount") or 0
        usage["total_tokens"] += meta.get("totalTokenCount") or 0
        usage["gemini_calls"] += 1
    parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts", [])
    return "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()


_ranker_ok = True  # set to False if the ranker is not available, so we stop trying


def search(query):
    """Fetch TOP_K candidate passages, re-rank them, and keep the best KEEP."""
    global _ranker_ok
    config = {"topK": TOP_K}
    if RERANKER and _ranker_ok:
        config["ranking"] = {"rankService": {"modelName": RERANKER}}
    body = {
        "vertexRagStore": {"ragResources": [{"ragCorpus": corpus_name()}]},
        "query": {"text": query, "ragRetrievalConfig": config},
    }
    try:
        data = call("POST", ":retrieveContexts", body)
    except RuntimeError as e:
        if "ranking" not in config:
            raise
        log.error("Re-ranking not available, searching without it from now on: %s", e)
        _ranker_ok = False
        del config["ranking"]
        data = call("POST", ":retrieveContexts", body)
    contexts = (data.get("contexts") or {}).get("contexts", [])
    if "ranking" not in config:
        # No ranker: order by vector distance (smaller is closer), when the API gives one.
        contexts.sort(key=lambda c: c.get("distance", c.get("score", 0)))
    passages = []
    for c in contexts[:KEEP]:
        source = c.get("sourceDisplayName") or c.get("sourceUri", "").rsplit("/", 1)[-1]
        passages.append((source or "document", c.get("text", "")[:MAX_PASSAGE_CHARS or None]))
    log.info("search: %d candidates, kept %d, ranked=%s, chars=%d", len(contexts), len(passages),
             "ranking" in config, sum(len(t) for _, t in passages))
    return passages


# ---------------------------------------------------------------- the bot
memory_signer = URLSafeSerializer(config.SESSION_SECRET or uuid.uuid4().hex, salt="chat-memory")


def pack_memory(user, memory):
    """Chat memory travels in the browser, signed, so it cannot be edited, or used after this login ends."""
    return memory_signer.dumps({**memory, "login": user["login_id"]})


def unpack_memory(user, packed):
    """The memory this server signed earlier for this login, or an empty one."""
    try:
        memory = memory_signer.loads(str(packed or ""))
        if memory.get("login") == user["login_id"]:
            return memory
    except BadData:
        log.warning("Chat memory was missing or not valid; starting fresh")
    return {}


def answer(question, memory, info):
    """Answer one question. Fills `info` with the search query, sources, new chat summary and token counts."""
    summary = memory.get("summary", "")
    info["summary"] = summary
    if PERSONAL_NUMBER.search(question):
        return PERSONAL_REPLY, "blocked-personal"
    if MONEY_WORDS.search(question):
        return MONEY_REPLY, "blocked-money"

    usage = info["usage"]
    last_q, last_a = memory.get("question", ""), memory.get("answer", "")

    # Step 2: one Gemini call does two jobs: fold the last question and answer into a short running
    # summary of the chat, and write one English search query (so Hindi or Marathi questions still
    # find English documents). The full earlier answers are never sent to Gemini again.
    prompt = (
        f"Summary of the chat so far:\n{summary or '(none)'}\n\n"
        f"Last question:\n{last_q or '(none)'}\n\nLast answer:\n{last_a or '(none)'}\n\n"
        f"New question:\n{question}"
    )
    raw = gemini(
        "You keep a chat summary and write a document search query. Return JSON with two keys. "
        "\"summary\": an updated summary of the chat so far, folding the last question and answer "
        "into the existing summary. Keep what the user asked, the key facts and rules given, names, "
        "numbers and document names; drop greetings and repetition. At most 120 words, in English. "
        "Do not include the new question. "
        "\"query\": ONE short, complete search query in English for the new question, filling in "
        "anything a follow-up leaves out from the summary.",
        [{"role": "user", "parts": [{"text": prompt}]}],
        usage,
        json_out=True,
    )
    query = question
    try:
        out = json.loads(raw)
        summary = str(out.get("summary") or summary).strip()[:MAX_SUMMARY_CHARS]
        query = str(out.get("query") or question).strip()
    except (ValueError, AttributeError):
        log.error("Could not read summary/query JSON, using the question as the query")
    info["summary"] = summary
    info["search_query"] = query

    # Step 3: search the corpus
    passages = search(query)
    info["sources"] = sorted({name for name, _ in passages})
    docs = "\n\n".join(f"[Document: {name}]\n{text}" for name, text in passages)

    # Step 4: answer from the passages only, with the chat summary for context
    system = GUARDRAILS
    if summary:
        system += "\n\nEARLIER CHAT (summary, for context only; not a source of facts):\n" + summary
    system += "\n\nDOCUMENTS (the only source for SSPL, regulatory and compliance facts):\n" + (
        docs or "No matching documents were found."
    )
    reply = gemini(system, [{"role": "user", "parts": [{"text": question}]}], usage)
    return reply or ERROR_REPLY, "answered" if passages else "not-found"


# ---------------------------------------------------------------- usage log (BigQuery)
def mask(text):
    """Hide long numbers (account, phone, Aadhaar) before anything is stored."""
    return PERSONAL_NUMBER.sub("[number removed]", text or "")


def who_is_asking(data):
    """The signed-in user, the visit and the device, for the usage log."""
    return {
        # sent as visit_id: a field named session_id trips the Cloud Armor WAF
        "session_id": activity.clean(data.get("visit_id"), 64),
        "source": activity.clean(data.get("source"), 100),  # e.g. ?src=pune-dccb in the link you share
        "user_email": g.user["email"],
        "user_id": g.user["sub"],
        "login_id": g.user["login_id"],
        "page_url": str(data.get("page_url", ""))[:300],
        "referrer": str(data.get("referrer", ""))[:300],
        "browser_language": activity.clean(data.get("language"), 20),
        **activity.device(),
    }


# ---------------------------------------------------------------- web routes
def static_version():
    """Changes when a page file changes, so browsers fetch the new one after a deploy."""
    digest = hashlib.sha256()
    for path in sorted((HERE / "static").glob("*.*")):
        digest.update(path.read_bytes())
    return digest.hexdigest()[:10]


VERSION = static_version()


@app.context_processor
def page_values():
    first, _, rest = config.APP_NAME.partition(" ")
    return {"app_name": config.APP_NAME, "name_first": first, "name_rest": rest, "v": VERSION}


@app.get("/")
@auth.login_required(page=True)
def home():
    activity.event("chat_opened", g.user, auth.source_tag())
    return render_template("chat.html", user=g.user, warn=config.WARN_SECONDS)


# Public pages. Google asks for these three links before the login screen can be published.
@app.get("/about")
@app.get("/privacy")
@app.get("/terms")
def info_page():
    contact = f"Write to {config.CONTACT_EMAIL}." if config.CONTACT_EMAIL else "Please ask your SSPL contact."
    pages = {"/about": "about.html", "/privacy": "privacy.html", "/terms": "terms.html"}
    return render_template(pages[request.path], contact=contact, domains=" or ".join(sorted(config.ALLOWED_DOMAINS)))


@app.get("/logo")
def logo():
    # Put the official SSPL logo next to main.py as logo.png (or logo.svg / logo.jpg).
    for name in ("logo.png", "logo.svg", "logo.jpg", "logo.jpeg", "logo.webp"):
        if (HERE / name).exists():
            return send_file(HERE / name)
    return "", 404  # the page then shows an "SSPL" badge instead


@app.get("/health")  # not /healthz: Cloud Run reserves some paths that end in z
def health():
    return "ok"


@app.post("/chat")
@auth.login_required()
def chat():
    security.check_same_site(g.user)
    data = request.get_json(silent=True)  # None unless the request says it is JSON
    if not isinstance(data, dict):
        abort(415)
    if not security.limiter.allow("chat:" + g.user["sub"], config.CHATS_PER_MINUTE):
        activity.event("rate_limited", g.user, "chat")
        abort(429)
    question = str(data.get("message") or "").strip()[:2000]
    if not question:
        return jsonify(reply="Please type a question.")
    memory = unpack_memory(g.user, data.get("memory")) if data.get("memory") else {}
    turn = memory.get("turn", 0) + 1
    started = time.time()
    info = {"usage": {"input_tokens": 0, "output_tokens": 0, "thinking_tokens": 0,
                      "total_tokens": 0, "gemini_calls": 0},
            "search_query": "", "sources": [], "summary": ""}
    error = ""
    try:
        reply, outcome = answer(question, memory, info)
    except Exception as e:  # show a friendly message, keep the detail in the logs
        log.error("Could not answer: %s", e)
        reply, outcome, error = ERROR_REPLY, "error", str(e)[:500]
    log.info("outcome=%s question_chars=%d", outcome, len(question))

    request_id = str(uuid.uuid4())
    created_at, created_at_ist = activity.now_pair()
    activity.save_row({
        "request_id": request_id,
        "created_at": created_at,
        "created_at_ist": created_at_ist,  # India time, for easy reading
        **who_is_asking(data),
        "question": mask(question),
        "search_query": mask(info["search_query"]),
        "reply": reply,
        "outcome": outcome,
        "sources": info["sources"],
        **info["usage"],
        "model": MODEL,
        "corpus": CORPUS,
        "turn": turn,
        "latency_ms": int((time.time() - started) * 1000),
        "error": error,
    }, activity.BQ_TABLE, request_id)
    # The question is masked here too, so a number typed by mistake never reaches Gemini on the next turn.
    memory = {"summary": info["summary"], "question": mask(question), "answer": reply[:MAX_LAST_CHARS], "turn": turn}
    return auth.with_time_left(jsonify(reply=reply, memory=pack_memory(g.user, memory)), g.user)


if __name__ == "__main__":  # local run: python main.py
    app.run(host="127.0.0.1", port=int(os.environ.get("PORT", "8080")))
