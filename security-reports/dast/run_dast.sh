#!/usr/bin/env bash
# Live attack scan with OWASP ZAP, logged out and logged in, against a local copy of the app.
# The app runs over https with its real code; Google is replaced by demo/fake_google.py.
# Needs ZAP (zaproxy.org), openssl, and: pip install -r requirements.txt
# Usage: ZAP=/path/to/zap.sh ./security-reports/dast/run_dast.sh
set -euo pipefail
HERE=$(cd "$(dirname "$0")" && pwd)
ROOT=$(cd "$HERE/../.." && pwd)
ZAP=${ZAP:-zap.sh}
TMP=$(mktemp -d)

openssl req -x509 -newkey rsa:2048 -nodes -keyout "$TMP/key.pem" -out "$TMP/cert.pem" -days 2 \
  -subj /CN=localhost -addext subjectAltName=DNS:localhost 2>/dev/null
export BASE_URL=https://localhost:8443 FAKE_GOOGLE=http://127.0.0.1:9090
export CHATS_PER_MINUTE=1000000 LOGINS_PER_MINUTE=1000000 IDLE_MINUTES=600 MAX_HOURS=24  # so limits do not hide a weakness
cd "$ROOT/demo"
python -c "
import logging, fake_google
from werkzeug.serving import make_server
logging.getLogger('werkzeug').setLevel(40)
make_server('127.0.0.1', 9090, fake_google.app, threaded=True).serve_forever()" &
GOOGLE_PID=$!
gunicorn -c ../gunicorn.conf.py -b 127.0.0.1:8443 --certfile "$TMP/cert.pem" --keyfile "$TMP/key.pem" demo_app:app > "$TMP/app.log" 2>&1 &
APP_PID=$!
trap 'kill $GOOGLE_PID $APP_PID' EXIT
sleep 5

mapfile -t LOGIN < <(python "$HERE/get_login.py")
for run in logged-out logged-in; do
  sed -e "s|@COOKIE@|${LOGIN[0]}|" -e "s|@CSRF@|${LOGIN[1]}|" -e "s|@OUT@|$HERE|" "$HERE/zap-$run.yaml" > "$TMP/$run.yaml"
  "$ZAP" -cmd -silent -dir "$TMP/zap-$run" -autorun "$TMP/$run.yaml" | grep -E "activeScan finished|spider found|succeeded|rror" || true
done
python - "$HERE" <<'PY'
import json, sys
for run in ("logged-out", "logged-in"):
    alerts = [a for s in json.load(open(f"{sys.argv[1]}/zap-{run}.json"))["site"] for a in s["alerts"]]
    count = {level: sum(a["riskcode"] == code for a in alerts) for level, code in (("High", "3"), ("Medium", "2"), ("Low", "1"), ("Info", "0"))}
    print(run, count, [a["name"] for a in alerts])
PY
echo "server errors during the scan: $(grep -c ERROR "$TMP/app.log" || true)"
