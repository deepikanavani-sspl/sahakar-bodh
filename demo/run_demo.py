"""Try the whole app on your own computer, with no Google Cloud project:

    pip install -r requirements.txt -r requirements-dev.txt
    python demo/run_demo.py

App: http://localhost:8080   Rows sent to BigQuery: http://localhost:9090/tables
"""
import os
import sys
import threading
from pathlib import Path

sys.path.insert(0, str(Path(__file__).parent))
os.environ.setdefault("IDLE_MINUTES", "2")

from werkzeug.serving import make_server  # noqa: E402

import demo_app  # noqa: E402
import fake_google  # noqa: E402

if __name__ == "__main__":
    fake_google.overrides["delay"] = 1
    threading.Thread(target=make_server("127.0.0.1", 9090, fake_google.app, threaded=True).serve_forever, daemon=True).start()
    print("App: http://localhost:8080   Rows sent to BigQuery: http://localhost:9090/tables   Stop: Ctrl+C")
    make_server("127.0.0.1", 8080, demo_app.app, threaded=True).serve_forever()
