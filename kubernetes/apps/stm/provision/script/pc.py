"""A small Paperclip board client (standard library only).

It signs in as a local board user with a cookie jar, as the browser does. Paperclip checks the
Origin header of every request against its trusted origins, so the client sends the
container's own origin (http://paperclip:3100 is trusted because `paperclip` is an allowed
hostname).
"""
import http.cookiejar
import json
import os
import urllib.error
import sys
import urllib.request
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import roles  # noqa: E402

BOARD_ROLE = roles.load().company["board_role"]  # the human board login role
BOARD_NAME = "STM Board"


class ApiError(Exception):
    def __init__(self, status: int, body: str):
        super().__init__(f"HTTP {status}: {body[:300]}")
        self.status, self.body = status, body


class InternalOriginPolicy(http.cookiejar.DefaultCookiePolicy):
    """Send Secure cookies over the plain-http internal origin.

    Paperclip is configured with an https public URL, so Better Auth marks its session cookie
    `Secure` (and `__Secure-` prefixed). This client reaches Paperclip over the cluster-internal
    http origin, where the default policy would withhold that cookie and the claim would 401.
    """

    def return_ok_secure(self, cookie, request):
        return True


class Board:
    def __init__(self, base: str | None = None, password: str | None = None):
        self.base = (base or os.environ.get("PAPERCLIP_URL", "http://paperclip:3100")).rstrip("/")
        self.email = os.environ[f"{BOARD_ROLE}-EMAIL"]
        self.password = password or os.environ[f"{BOARD_ROLE}-PASSWORD"]
        self.jar = http.cookiejar.CookieJar(policy=InternalOriginPolicy())
        self.opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.jar))

    def raw(self, method: str, path: str, body=None, headers=None, bearer: str | None = None):
        """Return (status, parsed body) without raising on an HTTP error."""
        hdrs = {"Content-Type": "application/json", "Origin": self.base, **(headers or {})}
        if bearer:
            hdrs["Authorization"] = f"Bearer {bearer}"
        request = urllib.request.Request(self.base + path, method=method, headers=hdrs,
                                         data=json.dumps(body).encode() if body is not None else None)
        opener = urllib.request.build_opener() if bearer else self.opener  # a key call carries no cookie
        try:
            with opener.open(request, timeout=60) as response:
                status, text = response.status, response.read().decode()
        except urllib.error.HTTPError as err:
            status, text = err.code, err.read().decode(errors="replace")
        try:
            return status, json.loads(text) if text else None
        except ValueError:
            return status, text

    def call(self, method: str, path: str, body=None, **kw):
        status, data = self.raw(method, path, body, **kw)
        if status >= 400:
            raise ApiError(status, json.dumps(data) if not isinstance(data, str) else data)
        return data

    def sign_in(self) -> None:
        """Create the board user on first use, sign in, and claim the instance if unclaimed."""
        creds = {"email": self.email, "password": self.password}
        status, _ = self.raw("POST", "/api/auth/sign-up/email", {**creds, "name": BOARD_NAME})
        self.call("POST", "/api/auth/sign-in/email", creds)
        health = self.call("GET", "/api/health")
        if health.get("bootstrapStatus") == "bootstrap_pending":
            self.call("POST", "/api/bootstrap/claim", {})
