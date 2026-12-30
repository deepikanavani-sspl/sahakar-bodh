"""Log in through the stand-in Google and print cookie + csrf for the scanner."""
import re, requests, urllib3
from urllib.parse import urlsplit, parse_qsl
urllib3.disable_warnings()
s = requests.Session(); s.verify = False; s.trust_env = False
B = "https://localhost:8443"
r = s.get(B + "/auth/google", allow_redirects=False)
args = dict(parse_qsl(urlsplit(r.headers["Location"]).query)); args["email"] = "asha.demo@sahakarsarathi.co.in"
r = requests.post("http://127.0.0.1:9090/pick", data=args, allow_redirects=False)
r = s.get(r.headers["Location"], allow_redirects=False); assert r.headers["Location"] == "/", r.headers
page = s.get(B + "/").text
print(s.cookies.get("__Host-bodh_login")); print(re.search(r'data-csrf="([^"]+)"', page).group(1))
