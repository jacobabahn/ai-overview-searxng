import time

import httpx

BASE = "http://127.0.0.1:8899"


def wait_ready() -> None:
    deadline = time.monotonic() + 30
    while True:
        try:
            if httpx.get(f"{BASE}/healthz", timeout=1).status_code == 200:
                return
        except httpx.HTTPError:
            pass
        if time.monotonic() >= deadline:
            raise RuntimeError("Test SearXNG did not become ready on port 8899")
        time.sleep(0.2)
