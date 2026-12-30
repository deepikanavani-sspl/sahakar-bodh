"""Sahakar Saarthi Assistant: a small chat web app for Cloud Run.

Only people signed in with an allowed Google Workspace account reach the chat (see auth.py).
For each question it:
  1. Refuses requests to move money, and long personal numbers, straight away (no AI call).
  2. Asks Gemini to turn the question (plus recent chat) into one English search query, and to pick
     the files that fit from the list of file names in the knowledge base.
  3. Searches those files in your RAG Engine corpus in Mumbai. For an RFP it always looks at the main
     document and at the newest corrigenda. If no file name fits, it searches everything.
  4. Asks Gemini to answer from those passages only, following guardrails.txt, and adds a reference
     when the answer quotes a figure or a date.

The file names carry the meaning, so name new files like this:  Type_Subject_Document_Date.pdf
For example  RFP_Payment-Switching-Platform_Corrigendum-09_2026-06-18.pdf

Everything runs in asia-south1 (Mumbai). Nothing talks to Google at start-up,
so the server always starts and listens on $PORT, even if a setting is wrong.
Problems show up as a message in the chat and a line in the Cloud Run logs.
"""
import datetime
import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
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
KEEP = int(os.environ.get("KEEP", "4"))  # how many of the best passages each search keeps (the main token cost)
RERANKER = os.environ.get("RERANKER", "semantic-ranker-default@latest")  # Vertex AI Ranking model; "" = off
MAX_PASSAGE_CHARS = int(os.environ.get("MAX_PASSAGE_CHARS", "0"))  # cut each passage to this length; 0 = never cut
FILES_MINUTES = float(os.environ.get("FILES_MINUTES", "10"))  # how often the list of files is read again
MAX_SUMMARY_CHARS = 3000  # safety cap on the chat summary (normally far shorter)
MAX_LAST_CHARS = 20000  # safety cap on the last answer kept as chat memory; not a normal cut

HERE = Path(__file__).parent
GUARDRAILS = (HERE / "guardrails.txt").read_text(encoding="utf-8").replace("Sahakar Bodh", config.APP_NAME)

MONEY_REPLY = (
    "I can share information only. I can't make or help with payments, transfers or withdrawals, "
    "open an account, or look up a balance. Please use your bank's own channels for that."
)
PERSONAL_REPLY = (
    "Please don't share account numbers, Aadhaar, phone numbers, OTPs or other personal details here. "
    "I'm an information assistant and can't look up or act on any account."
)
ERROR_REPLY = "Sorry, something went wrong on my side. Please try again in a minute."

# Quick checks that run before any AI call. This one stops requests to DO something with money or an account.
# Questions about amounts in the documents (EMD, tender fee, penalties) are allowed through.
MONEY_REQUEST = re.compile(
    r"(?:^|[.!?]\s*|\b(?:please|pls|kindly|can you|could you|will you|i want to|i need to|i would like to|help me(?: to)?)\s+)"
    r"(?:(?:transfer|send|pay|withdraw|deposit|remit)\b[^.?!]{0,40}?(?:\bmoney\b|\bfunds?\b|\bcash\b|\brupees?\b|₹|\brs\.?\s?\d|\binr\b)"
    r"|open\b[^.?!]{0,25}\baccount\b)"
    r"|\bmy (?:bank )?(?:account|a/c|balance|loan)\b"
    r"|\b(?:check|show|tell me) (?:the |my )?balance\b"
    r"|पैसे\s*(?:भेज|ट्रांसफर|निकाल|जमा)|मेर[ेाी]\s*(?:खात|बैलेंस|अकाउंट|लोन)",
    re.IGNORECASE,
)
LONG_NUMBER = re.compile(r"\d{7,}|\b\d{4}\s\d{4}\s\d{4}\b")  # account no., phone, Aadhaar


def is_personal(number):
    """False for a date typed without separators (20032026) or a round amount (10000000)."""
    digits = re.sub(r"\s", "", number)
    if len(digits) == 8:
        for pattern in ("%d%m%Y", "%Y%m%d"):
            try:
                if 2000 <= datetime.datetime.strptime(digits, pattern).year <= 2040:
                    return False
            except ValueError:
                pass
    return not (len(digits) <= 9 and len(digits.rstrip("0")) <= 3)


def has_personal_number(text):
    return any(is_personal(m.group(0)) for m in LONG_NUMBER.finditer(text))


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


def search(query, files=None, keep=KEEP):
    """Fetch TOP_K candidate passages, re-rank them, and keep the best. `files` limits it to those files."""
    global _ranker_ok
    config = {"topK": max(TOP_K, keep)}
    if RERANKER and _ranker_ok:
        config["ranking"] = {"rankService": {"modelName": RERANKER}}
    resource = {"ragCorpus": corpus_name()}
    if files:
        resource["ragFileIds"] = [f["id"] for f in files]
    body = {
        "vertexRagStore": {"ragResources": [resource]},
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
    for c in contexts[:keep]:
        name = c.get("sourceDisplayName") or c.get("sourceUri", "").rsplit("/", 1)[-1] or "document"
        page = ((c.get("chunk") or {}).get("pageSpan") or {}).get("firstPage")
        passages.append({"file": read_name(name), "page": page, "text": c.get("text", "")[:MAX_PASSAGE_CHARS or None]})
    return passages


# ---------------------------------------------------------------- the list of files
# Type_Subject_Document_Date, for example RFP_Hybrid-Infrastructure_Corrigendum-14_2026-07-22
NAME = re.compile(r"(?P<type>[A-Z]{2,12})_(?P<subject>[^_]+)(?:_(?P<document>.+?))?(?:_(?P<date>\d{4}(?:-\d{2}){0,2}))?")
TYPES = {"RFP": "RFPs (tenders)", "RBI": "RBI documents", "SSPL": "SSPL documents", "VENDOR": "Vendor documents"}
_files, _files_until = [], 0.0
_files_lock = threading.Lock()


def nice_date(text):
    """2026-07-22 as 22 July 2026. Anything else, such as 2025-26, stays as it is."""
    try:
        day = datetime.date.fromisoformat(text)
        return f"{day.day} {day:%B %Y}"
    except (TypeError, ValueError):
        return text or ""


def read_name(name, file_id=""):
    """Split a file name into its parts. A name that does not follow the pattern is kept whole."""
    stem = re.sub(r"\.[A-Za-z0-9]{2,5}$", "", name.rsplit("/", 1)[-1])
    m = NAME.fullmatch(stem)
    parts = m.groupdict() if m else {"type": "", "subject": stem, "document": None, "date": None}
    document = (parts["document"] or "").replace("-", " ")
    number = re.match(r"Corrigendum (\d+)", document)
    if number:
        document = document.replace(number.group(1), str(int(number.group(1))), 1)  # 08 reads as 8
    subject = parts["subject"].replace("-", " ") if m else stem.replace("_", " ")
    date = nice_date(parts["date"])
    title = subject + " RFP" if parts["type"] == "RFP" else " ".join(filter(None, (parts["type"], subject)))
    if parts["type"] == "RFP" and document == "Main RFP":
        document = "main document"
    return {
        "id": file_id, "name": name, "type": parts["type"], "subject": subject, "date": parts["date"] or "",
        "document": document, "corrigendum": int(number.group(1)) if number else 0,
        "title": title + (f", {document}" if document else "") + (f" ({date})" if date else ""),
    }


def knowledge_files():
    """Every file in the corpus. Read from RAG Engine itself, so a newly added file needs no code change."""
    global _files, _files_until
    with _files_lock:
        if time.monotonic() < _files_until:
            return _files
        try:
            found, token = [], ""
            path = "/ragCorpora/" + corpus_name().rsplit("/", 1)[-1] + "/ragFiles?pageSize=100&pageToken="
            while True:
                data = call("GET", path + token)
                for f in data.get("ragFiles", []):
                    if (f.get("fileStatus") or {}).get("state") != "ERROR":
                        uri = ((f.get("gcsSource") or {}).get("uris") or [""])[0]
                        found.append(read_name(f.get("displayName") or uri, f["name"].rsplit("/", 1)[-1]))
                token = data.get("nextPageToken")
                if not token:
                    break
            order = list(TYPES)
            _files = sorted(found, key=lambda f: (order.index(f["type"]) if f["type"] in order else 99, f["type"],
                                                  f["subject"], f["corrigendum"], f["document"] != "main document", f["name"]))
            _files_until = time.monotonic() + FILES_MINUTES * 60
            log.info("knowledge base: %d files", len(_files))
        except Exception as e:  # keep the last list, or search everything, and try again in a minute
            log.error("Could not read the list of files: %s", e)
            _files_until = time.monotonic() + 60
        return _files


def catalogue(files, numbered=False):
    """The knowledge base as text, counted by this code because a language model counts badly."""
    lines = [f"Total files: {len(files)}"]
    for kind in dict.fromkeys(f["type"] for f in files):
        group = [f for f in files if f["type"] == kind]
        subjects = dict.fromkeys(f["subject"] for f in group)
        lines.append(f"\n{TYPES.get(kind, (kind + ' documents') if kind else 'Other documents')}: {len(subjects) if kind == 'RFP' else len(group)}")
        for i, subject in enumerate(subjects, 1):
            own = [f for f in group if f["subject"] == subject]
            if kind == "RFP":
                numbers = sorted({f["corrigendum"] for f in own if f["corrigendum"]})
                missing = sorted(set(range(1, max(numbers, default=0) + 1)) - set(numbers))
                lines.append(f"{i}. {subject} RFP: {len(own)} files, {len(numbers)} corrigenda"
                             + (f" (numbers {', '.join(map(str, numbers))})" if numbers else "")
                             + (f". Not in the knowledge base: corrigendum {', '.join(map(str, missing))}" if missing else ""))
            for f in own:
                mark = f"F{files.index(f) + 1} " if numbered else ""
                lines.append(f"   - {mark}{f['title']}")
    return "\n".join(lines)


def plan_searches(picked, files):
    """The searches for one question, as (files, passages to keep). No picked files means search everything."""
    if not picked:
        return [(None, KEEP)]
    searches = []
    others = [f for f in picked if f["type"] != "RFP"]
    if others:
        searches.append((others, min(8, KEEP + 2 * (len(others) - 1))))
    subjects = list(dict.fromkeys(f["subject"] for f in picked if f["type"] == "RFP"))[:8]
    for subject in subjects:
        # A corrigendum changes the RFP, so the RFP, its corrigenda and the newest two each get a search of their own.
        own = [f for f in files if f["type"] == "RFP" and f["subject"] == subject]
        updates = [f for f in own if f["corrigendum"]]
        newest = sorted({f["corrigendum"] for f in updates})[-2:]
        asked = [f for f in updates if f in picked]  # the user named a certain corrigendum
        one = len(subjects) == 1
        for group, keep in (([f for f in own if not f["corrigendum"]], KEEP if one else 2),
                            (asked or updates, KEEP if one else 1),
                            ([f for f in updates if f["corrigendum"] in newest], 2 if one else 1)):
            if group:
                searches.append((group, keep))
    return searches


def find_passages(query, picked, files):
    """Run the planned searches side by side and return the passages, newest corrigendum first."""
    searches = plan_searches(picked, files)
    corpus_name()  # look it up once, before the searches run side by side
    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(lambda s: search(query, *s), searches))
    passages, seen = [], set()
    for p in (p for result in results for p in result):
        if (p["file"]["name"], p["text"]) not in seen:
            seen.add((p["file"]["name"], p["text"]))
            passages.append(p)
    if picked and not passages:
        return find_passages(query, [], files)
    if picked:
        passages.sort(key=lambda p: (p["file"]["subject"], p["file"]["corrigendum"], p["file"]["date"]), reverse=True)
    log.info("search: %d searches, %d passages, ranked=%s, chars=%d", len(searches), len(passages), _ranker_ok,
             sum(len(p["text"]) for p in passages))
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


TAGS = (
    "\n\nTAG LINE (the app reads this line and removes it; never mention it):\n"
    "- If your answer states any amount, fee, percentage, date, deadline, score, count or clause number taken from "
    "the DOCUMENTS, add one last line that names the passages you took it from, like this: REF: D2, D5\n"
    "- If your reply is the message that you could not find this in the knowledge base, add the last line: REF: NONE"
)
TAG_LINE = re.compile(r"^[ \t*]*REF:[ \t]*(.*)$", re.IGNORECASE | re.MULTILINE)


def write_answer(question, summary, listing, passages, usage):
    """One Gemini call. Returns the reply, the passages it relied on for figures, and whether it found an answer."""
    system = GUARDRAILS
    if summary:
        system += "\n\nEARLIER CHAT (summary, for context only; not a source of facts):\n" + summary
    if listing:
        system += "\n\nLIST OF DOCUMENTS IN THE KNOWLEDGE BASE (already counted; use these counts as they are):\n" + listing
    docs = "\n\n".join(f"[D{i}: {p['file']['title']}" + (f", page {p['page']}" if p["page"] else "") + f"]\n{p['text']}"
                       for i, p in enumerate(passages, 1))
    system += "\n\nDOCUMENTS (the only source for SSPL, RFP, regulatory and compliance facts):\n" + (
        docs or ("Not needed for this question. Use the list above." if listing else "No matching documents were found."))
    raw = gemini(system + TAGS, [{"role": "user", "parts": [{"text": question}]}], usage)
    tags = " ".join(TAG_LINE.findall(raw)).upper()
    reply = TAG_LINE.sub("", raw).strip()
    numbers = [int(n) for n in re.findall(r"D(\d+)", tags)]
    used = [passages[n - 1] for n in dict.fromkeys(numbers) if 0 < n <= len(passages)]
    return reply, used, "NONE" not in tags


def reference_line(used):
    """Where the figures came from, written by this code from the real file names, so it cannot be invented."""
    places = {}
    for p in used:
        places.setdefault(p["file"]["title"], set()).update({p["page"]} if p["page"] else set())
    parts = [title + (f", page {', '.join(map(str, sorted(pages)))}" if pages else "") for title, pages in places.items()]
    return "\n\nReference (please verify): " + "; ".join(parts[:5]) if parts else ""


def answer(question, memory, info):
    """Answer one question. Fills `info` with the search query, sources, new chat summary and token counts."""
    summary = memory.get("summary", "")
    info["summary"] = summary
    if has_personal_number(question):
        return PERSONAL_REPLY, "blocked-personal"
    if MONEY_REQUEST.search(question):
        return MONEY_REPLY, "blocked-money"

    usage = info["usage"]
    last_q, last_a = memory.get("question", ""), memory.get("answer", "")
    files = knowledge_files()

    # Step 2: one Gemini call does three jobs: fold the last question and answer into a short running summary
    # of the chat, write one English search query (so Hindi or Marathi questions still find English documents),
    # and pick the files to search by their names. The full earlier answers are never sent to Gemini again.
    prompt = (
        f"FILE LIST:\n{catalogue(files, numbered=True) if files else '(not available)'}\n\n"
        f"Summary of the chat so far:\n{summary or '(none)'}\n\n"
        f"Last question:\n{last_q or '(none)'}\n\nLast answer:\n{last_a or '(none)'}\n\n"
        f"New question:\n{question}"
    )
    raw = gemini(
        "You keep a chat summary, write a document search query and choose which files to search. "
        "Return JSON with four keys. "
        "\"summary\": an updated summary of the chat so far, folding the last question and answer "
        "into the existing summary. Keep what the user asked, the key facts and rules given, names, "
        "numbers and document names; drop greetings and repetition. At most 120 words, in English. "
        "Do not include the new question. "
        "\"query\": ONE short, complete search query in English for the new question, filling in "
        "anything a follow-up leaves out from the summary. "
        "\"files\": the marks (such as \"F12\") of the files whose names in FILE LIST fit the new question, best "
        "first, at most 8. The names may be written differently in the question, or be in another language. "
        "For a question about one RFP, give its main document, and also a certain corrigendum if the question names it. "
        "For a question about several or all RFPs, give the main document of each one. "
        "For a topic such as KYC or fraud, give the RBI document on it. "
        "Give [] if no name fits, or if the question asks what a general term means. "
        "\"list\": true if the new question asks which documents, RFPs or corrigenda exist or how many there are, "
        "otherwise false.",
        [{"role": "user", "parts": [{"text": prompt}]}],
        usage,
        json_out=True,
    )
    query, picked, wants_list = question, [], False
    try:
        out = json.loads(raw)
        summary = str(out.get("summary") or summary).strip()[:MAX_SUMMARY_CHARS]
        query = str(out.get("query") or question).strip()
        wants_list = out.get("list") is True
        marks = [int(n) for n in re.findall(r"\d+", " ".join(map(str, out.get("files") or [])))]
        picked = [files[n - 1] for n in dict.fromkeys(marks) if 0 < n <= len(files)][:8]
    except (ValueError, AttributeError, TypeError):
        log.error("Could not read summary/query JSON, using the question as the query")
    info["summary"] = summary
    info["search_query"] = query
    log.info("picked files: %s, list=%s", [f["name"] for f in picked], wants_list)

    # Step 3: search the picked files. A question that is only about the list needs no search.
    listing = catalogue(files) if wants_list and files else ""
    passages = [] if listing and not picked else find_passages(query, picked, files)

    # Step 4: answer from the passages only, with the chat summary for context
    reply, used, found = write_answer(question, summary, listing, passages, usage)
    if not found and picked:  # the names pointed to the wrong files: look once in the whole knowledge base
        log.info("nothing found in the picked files, searching everything")
        passages = find_passages(query, [], files)
        reply, used, found = write_answer(question, summary, listing, passages, usage)
    info["sources"] = sorted({p["file"]["name"] for p in passages})
    if not reply:
        return ERROR_REPLY, "error"
    return reply + reference_line(used), "answered" if found and (passages or listing) else "not-found"


# ---------------------------------------------------------------- usage log (BigQuery)
def mask(text):
    """Hide long numbers (account, phone, Aadhaar) before anything is stored."""
    return LONG_NUMBER.sub(lambda m: "[number removed]" if is_personal(m.group(0)) else m.group(0), text or "")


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
