#!/usr/bin/env bash
# Source code scans. Needs: pip install bandit semgrep pip-audit detect-secrets
# and the Semgrep rules: git clone --depth 1 https://github.com/semgrep/semgrep-rules
set -uo pipefail
cd "$(dirname "$0")/.." || exit 1
RULES=${RULES:-./semgrep-rules}
OUT=security-reports
bandit -r . -x ./tests,./demo,./security-reports,./semgrep-rules -f txt -o $OUT/bandit.txt 2>/dev/null; tail -20 $OUT/bandit.txt
configs=()
for d in python/flask python/lang python/requests python/cryptography python/jwt python/jinja2 javascript/browser \
         javascript/lang javascript/audit html/security dockerfile bash generic problem-based-packs; do
  [ -d "$RULES/$d" ] && configs+=(--config "$RULES/$d")
done
semgrep scan --metrics=off --disable-version-check --quiet "${configs[@]}" \
  --exclude tests --exclude demo --exclude security-reports --exclude semgrep-rules --exclude __pycache__ --exclude .pytest_cache \
  --text --output $OUT/semgrep.txt --json-output=$OUT/semgrep.json . >/dev/null
python3 - <<'PY'
import json
d = json.load(open("security-reports/semgrep.json"))
print("semgrep files:", len(d["paths"]["scanned"]), "findings:", len(d["results"]))
for r in d["results"]:
    print(" ", r["extra"]["severity"], r["check_id"].split(".")[-1], r["path"], r["start"]["line"])
PY
pip-audit -r requirements.txt --no-deps --disable-pip 2>&1 | grep -v WARNING | tee $OUT/pip-audit.txt
detect-secrets scan --all-files --exclude-files "(^|/)(tests|demo|security-reports|semgrep-rules|__pycache__|.pytest_cache)/" > $OUT/secrets.json
python3 -c 'import json; r = json.load(open("security-reports/secrets.json"))["results"]; print("secrets found:", len(r), r)'
