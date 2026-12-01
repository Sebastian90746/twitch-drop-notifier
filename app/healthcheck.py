import sys
import urllib.request

from config import load_config

try:
    port = load_config()["web_ui_port"]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    opener.open(f"http://127.0.0.1:{port}/health", timeout=4)
except Exception as e:
    print(f"unhealthy: {e}")
    sys.exit(1)
