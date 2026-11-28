import sys
from urllib.request import urlopen

domain, port = sys.argv[1:]
with urlopen(f"http://127.0.0.1:{port}/api/{domain}/ready", timeout=2) as response:
    if response.status != 200:
        sys.exit(1)
