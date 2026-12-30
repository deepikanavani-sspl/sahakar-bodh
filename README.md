# Sahakar Bodh (Cooperative GPT), with Google login

The SSPL assistant on Cloud Run in Mumbai (asia-south1), at https://sahakar-bodh.sahakarconnect.com. Staff log in with their sahakarsarathi.co.in Google account, and BigQuery shows who did what. The chatbot itself (search, Gemini calls, guardrails) works as before.

Cloud Run builds this repository with the `Dockerfile` at the top. Everything in Google Cloud is set up by hand; the steps are in the guide "Sahakar Bodh sign-in: GCP setup guide".

## Environment variables

Set these on the Cloud Run service **before** connecting the repository. Until the five required ones are there, the app shows "not available" to everyone.

| Name | Value | Needed? |
|---|---|---|
| BASE_URL | https://sahakar-bodh.sahakarconnect.com | Required |
| GOOGLE_CLIENT_ID | From Google Auth Platform > Clients | Required |
| GOOGLE_CLIENT_SECRET | From the same place. Best kept in Secret Manager | Required |
| SESSION_SECRET | Your own long random text, 32 characters or more. Best kept in Secret Manager | Required |
| SESSION_BUCKET | Name of the CMEK bucket for login sessions | Required |
| GOOGLE_CLOUD_PROJECT, CORPUS, MODEL | As on the service today | Keep |
| ALLOWED_DOMAINS | sahakarsarathi.co.in | Default is fine |
| ORG_DOMAINS | gcp.sahakarsarathi.co.in | Default is fine |
| BLOCKED_USERS | Emails to lock out, separated by commas | Optional |
| IDLE_MINUTES | 15: logged out after this long without activity | Optional |
| MAX_HOURS | 8: logged out after this long in any case | Optional |
| PROXY_HOPS | 2 behind a load balancer, 1 without | Optional |
| CONTACT_EMAIL | Shown on the privacy and terms pages. Set it before you share the links | Recommended |
| APP_NAME | Sahakar Bodh. Set to Cooperative GPT to rename the page and the bot | Optional |
| BQ_DATASET, BQ_TABLE, BQ_ACTIVITY_TABLE | sahakar_bodh_logs, chat_log, user_activity | Optional |

KEEP, TOP_K, RERANKER and MAX_PASSAGE_CHARS work as before. Also available: CHATS_PER_MINUTE (15 per user), WARN_SECONDS (60).

Never put a secret in this repository.

## The files

| File | What it is |
|---|---|
| main.py | The chatbot and the chat route |
| auth.py | Google login, session timeout, logout |
| sessions.py | Login sessions, kept as small files in your bucket |
| activity.py | The two BigQuery logs |
| security.py | Security headers, forged-request checks, rate limits |
| config.py, gcp.py | Settings; the connection to Google Cloud |
| templates/, static/ | The pages, styles, browser code and fonts |
| templates/about.html, privacy.html, terms.html | Public pages at /about, /privacy and /terms, for the links Google asks for. Drafts: have SSPL approve the wording |
| guardrails.txt | The guardrail instructions, unchanged |
| Dockerfile, gunicorn.conf.py, requirements.txt | How Cloud Run builds and starts the app |
| bigquery/ | SQL for the CMEK tables and views, useful queries, and the schemas as JSON |
| demo/, tests/, security-reports/ | Local demo, automated tests, scan results. Not included in the container |

## Try it without Google Cloud

```
python3 -m venv venv && source venv/bin/activate
pip install -r requirements.txt -r requirements-dev.txt
python demo/run_demo.py
```
Open http://localhost:8080 and http://localhost:9090/tables (the rows BigQuery would receive). Google and the answers are simulated.

## Events in user_activity

| event_type | Meaning |
|---|---|
| login_success | Logged in |
| login_denied | A Google account that is not allowed. Only its domain is stored |
| login_failed | Something went wrong during login |
| chat_opened | Opened the chat page |
| logout | Pressed Log out, or logged in again in the same browser |
| session_timeout | No activity for IDLE_MINUTES |
| session_expired | Reached MAX_HOURS |
| access_removed | Blocked, or the domain was removed, while logged in |
| rate_limited | Too many requests in a minute |

Questions are in `chat_log`. The view `user_timeline` joins both.

## Tests and scans

```
python -m pytest                                          # 58 tests
./security-reports/run_sast.sh                            # Bandit, Semgrep, pip-audit, detect-secrets
ZAP=/path/to/zap.sh ./security-reports/dast/run_dast.sh   # OWASP ZAP, logged out and logged in
```
Results and what they do not cover: `security-reports/SUMMARY.md`.

## Updating packages

`requirements.txt` has exact versions. To update: `uv pip compile requirements.in -o requirements.txt --upgrade`, run the tests, push.
