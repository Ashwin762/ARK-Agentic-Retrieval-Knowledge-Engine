"""
Minimal fake Playwright objects for deterministic (no real browser) tests
of app/browser_automation.py's redirect-resolution logic. Mirrors the real
APIResponse shape confirmed live: .status (int), .headers (dict-like with
.get), and an async .server_addr() returning {"ipAddress": ..., "port": ...}.
"""


class FakeAPIResponse:
    def __init__(self, status: int, headers: dict = None, ip: str = "93.184.216.34"):
        self.status = status
        self.headers = headers or {}
        self._ip = ip

    async def server_addr(self):
        if self._ip is None:
            raise RuntimeError("no server_addr available")
        return {"ipAddress": self._ip, "port": 443}


class FakeAPIRequestContext:
    """context.request stand-in: .get(url, max_redirects=0, timeout=...) is
    async and returns the next scripted FakeAPIResponse for that URL."""
    def __init__(self, responses_by_url: dict):
        self._responses = responses_by_url
        self.calls = []

    async def get(self, url, max_redirects=0, timeout=None):
        self.calls.append(url)
        if url not in self._responses:
            raise RuntimeError(f"no fake response scripted for {url}")
        return self._responses[url]


class FakeContext:
    def __init__(self, responses_by_url: dict):
        self.request = FakeAPIRequestContext(responses_by_url)
