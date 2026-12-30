# Security checks, 30 December 2026

Every check ran on this exact code, on a local copy over https. Google (login, Gemini, Cloud Storage, BigQuery) was simulated by `demo/fake_google.py`.

## Results

| Check | Tool | Result |
|---|---|---|
| Python source (SAST) | Bandit 1.9.4 | 0 issues. 2 lines are marked as reviewed: Google's public token address, and a memory folder used by the server |
| Python, JavaScript, HTML, Docker source (SAST) | Semgrep 1.190.0, open-source rules | 1 informational note, accepted (below) |
| Known holes in packages | pip-audit 2.10.1 | None known in the 19 packages |
| Passwords or keys in the code | detect-secrets | None |
| Live attack scan, logged out (DAST) | OWASP ZAP 2.17.1, high strength | 0 High, 0 Medium, 0 Low, 2 informational |
| Live attack scan, logged in (DAST) | OWASP ZAP 2.17.1, high strength | 0 High, 0 Medium, 0 Low, 3 informational |
| Second live scanner (DAST) | Wapiti 3.3.8 | 0 vulnerabilities |
| Login, timeout, logout and log rules | 58 automated tests | All pass |

The accepted Semgrep note suggests pinning the Python base image to one fixed version. It is left as `python:3.12-slim` so each build picks up security updates.

## What was fixed in the original code

- A long number typed in one question was blocked, but was sent to Gemini with the next question as chat memory. It is now masked first.
- The browser could edit the chat summary that went into Gemini's instructions. The summary is now signed by the server.
- Fonts now come from the app itself, not from Google Fonts.

## What this does not cover

- **The deployed service.** Nothing here ran on your Google Cloud project. Repeat the ZAP scan on the deployed app, with permission from whoever owns security.
- **Formal certification.** These are tool results, not an audit. If SSPL or a bank needs a certificate, a CERT-In empanelled auditor has to issue it.
- **The container image.** It was not built or scanned here. Turn on Artifact Registry vulnerability scanning to check it.
- **Two ZAP rules.** The DOM script rule needs Firefox and was skipped. ZAP's own blind template-injection rule crashed on some requests. Script injection was tried by hand in Chrome on an earlier version with the same chat and login code, and none ran. The app never uses visitor input as a template.
- **AI behaviour.** Attempts to talk Gemini out of its guardrails were not tested.
- **Rate limits** are counted per running copy of the app, so with 3 copies the real limit can be up to 3 times higher.
