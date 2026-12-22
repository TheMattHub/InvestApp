"""Login for a remotely reachable InvestApp.

One user, set by INVESTAPP_AUTH_USERNAME / INVESTAPP_AUTH_PASSWORD. Browsers sign in on
`/login` and keep a signed cookie, so an app installed on a phone stays signed in. Scripts can
send the same credentials with HTTP Basic. With no credentials set (local use) everything is
open, except that requests sent by other websites are refused in every mode.
"""

import base64
import hashlib
import hmac
import logging
import secrets
import threading
import time
from html import escape
from urllib.parse import parse_qs, urlsplit

from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import HTMLResponse, PlainTextResponse, RedirectResponse, Response

from investapp.config import SOURCE_URL, Settings

logger = logging.getLogger(__name__)

SESSION_COOKIE = "investapp_session"
SESSION_SECONDS = 30 * 24 * 3600
_RENEW_BELOW = SESSION_SECONDS // 2  # a visit in the second half of the period renews the cookie

_PUBLIC_PATHS = {"/health", "/login"}
MCP_PATH = "/mcp"  # another assistant sends its own key, checked in routers/connection.py
_PUBLIC_PREFIX = "/static/"  # icons, manifest, chart library: nothing personal
_SAFE_METHODS = {"GET", "HEAD", "OPTIONS"}
_MAX_LOGIN_BODY = 4096

_MAX_FAILURES = 10
_FAILURE_WINDOW = 300.0  # seconds
_MAX_TRACKED_CLIENTS = 1000


class AuthConfigError(RuntimeError):
    """The login settings are unsafe or incomplete; the app must not start."""


def check_auth_config(settings: Settings) -> None:
    has_user, has_password = bool(settings.auth_username), bool(settings.auth_password)
    if has_user != has_password:
        raise AuthConfigError(
            "Set both INVESTAPP_AUTH_USERNAME and INVESTAPP_AUTH_PASSWORD, or neither."
        )
    if has_user:
        return
    if settings.environment.strip().lower() == "production":
        raise AuthConfigError(
            "INVESTAPP_ENV=production needs a login: set INVESTAPP_AUTH_USERNAME and "
            "INVESTAPP_AUTH_PASSWORD."
        )
    if settings.web_host not in ("127.0.0.1", "localhost", "::1"):
        logger.warning(
            "InvestApp listens on %s without a login: anyone on this network can open it. "
            "Set INVESTAPP_AUTH_USERNAME and INVESTAPP_AUTH_PASSWORD.",
            settings.web_host,
        )


class _FailureLimiter:
    """Counts failed sign-ins per client address, in memory."""

    def __init__(self) -> None:
        self._failures: dict[str, list[float]] = {}
        self._lock = threading.Lock()

    def _recent(self, client: str) -> list[float]:
        cutoff = time.monotonic() - _FAILURE_WINDOW
        return [t for t in self._failures.get(client, []) if t > cutoff]

    def blocked(self, client: str) -> bool:
        with self._lock:
            return len(self._recent(client)) >= _MAX_FAILURES

    def record(self, client: str) -> None:
        with self._lock:
            recent = [*self._recent(client), time.monotonic()]
            self._failures.pop(client, None)  # re-insert last, so the oldest client is dropped first
            self._failures[client] = recent
            if len(self._failures) > _MAX_TRACKED_CLIENTS:
                self._failures.pop(next(iter(self._failures)))

    def clear(self, client: str) -> None:
        with self._lock:
            self._failures.pop(client, None)


def _is_cross_site(request: Request) -> bool:
    """True when another website sent this state-changing request. Browsers attach the login to
    such requests, so without this check any page could post to InvestApp. Clients that are not
    browsers send neither header."""
    if request.method in _SAFE_METHODS:
        return False
    fetch_site = request.headers.get("sec-fetch-site")
    if fetch_site:
        return fetch_site not in ("same-origin", "none")
    origin = request.headers.get("origin")
    if origin is None:
        return False
    return urlsplit(origin).netloc.lower() != request.headers.get("host", "").lower()


class AuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app, username: str, password: str, app_name: str = "InvestApp") -> None:
        super().__init__(app)
        self._username = username.encode()
        self._password = password.encode()
        self._app_name = app_name
        self._enabled = bool(username and password)
        self._limiter = _FailureLimiter()
        # Derived from the credentials: sessions survive a restart, and changing the password
        # signs every device out. scrypt keeps a stolen cookie from being a cheap password oracle.
        self._key = (
            hashlib.scrypt(
                self._password, salt=b"investapp-session:" + self._username, n=2**14, r=8, p=1
            )
            if self._enabled
            else b""
        )

    async def dispatch(self, request: Request, call_next) -> Response:
        if _is_cross_site(request):
            response: Response = PlainTextResponse("Cross-site request refused", status_code=403)
        elif not self._enabled:
            if request.url.path == "/login":
                response = RedirectResponse("/", status_code=303)
            else:
                response = await call_next(request)
        else:
            response = await self._dispatch_with_login(request, call_next)
        response.headers.setdefault("X-Frame-Options", "DENY")
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        response.headers.setdefault("Referrer-Policy", "same-origin")
        return response

    async def _dispatch_with_login(self, request: Request, call_next) -> Response:
        path = request.url.path
        if path == "/login":
            return await self._login(request)
        if path in _PUBLIC_PATHS or path == MCP_PATH or path.startswith(_PUBLIC_PREFIX):
            return await call_next(request)

        remaining = self._session_remaining(request.cookies.get(SESSION_COOKIE, ""))
        if remaining > 0:
            if path == "/logout" and request.method == "POST":
                response: Response = RedirectResponse("/login", status_code=303)
                response.delete_cookie(SESSION_COOKIE, path="/")
                return response
            response = await call_next(request)
            if remaining < _RENEW_BELOW:
                self._set_session(request, response)
            return response

        authorization = request.headers.get("authorization", "")
        if authorization[:6].lower() == "basic ":
            client = self._client(request)
            if self._limiter.blocked(client):
                return self._too_many()
            if self._basic_ok(authorization[6:]):
                return await call_next(request)
            self._limiter.record(client)

        if request.method == "GET" and "text/html" in request.headers.get("accept", ""):
            return RedirectResponse("/login", status_code=303)
        # No WWW-Authenticate: it would open the browser's own password box over the page.
        return PlainTextResponse("Authentication required", status_code=401)

    async def _login(self, request: Request) -> Response:
        if request.method == "GET":
            if self._session_remaining(request.cookies.get(SESSION_COOKIE, "")) > 0:
                return RedirectResponse("/", status_code=303)
            return self._login_page()
        if request.method != "POST":
            return PlainTextResponse("Method not allowed", status_code=405)

        client = self._client(request)
        if self._limiter.blocked(client):
            return self._login_page("Too many attempts. Wait five minutes and try again.", 429)
        body = b""
        async for chunk in request.stream():
            body += chunk
            if len(body) > _MAX_LOGIN_BODY:
                return PlainTextResponse("Request too large", status_code=413)
        form = parse_qs(body.decode("utf-8", errors="replace"), keep_blank_values=True)
        if not self._credentials_ok(
            form.get("username", [""])[0].encode(), form.get("password", [""])[0].encode()
        ):
            self._limiter.record(client)
            return self._login_page("Wrong username or password.", 401)
        self._limiter.clear(client)
        response = RedirectResponse("/", status_code=303)
        self._set_session(request, response)
        return response

    # ── Credentials and sessions ──────────────────────────────────────

    def _credentials_ok(self, username: bytes, password: bytes) -> bool:
        user_ok = secrets.compare_digest(username, self._username)
        password_ok = secrets.compare_digest(password, self._password)
        return user_ok and password_ok

    def _basic_ok(self, encoded: str) -> bool:
        try:
            username, _, password = base64.b64decode(encoded).partition(b":")
        except ValueError:
            return False
        return self._credentials_ok(username, password)

    def _sign(self, expires: str) -> str:
        return hmac.new(self._key, expires.encode(), hashlib.sha256).hexdigest()

    def _session_remaining(self, cookie: str) -> float:
        """Seconds the session is still valid; 0 or less when missing, forged or expired."""
        expires, _, signature = cookie.partition(".")
        if not secrets.compare_digest(signature.encode(), self._sign(expires).encode()):
            return 0
        return int(expires) - time.time()

    def _set_session(self, request: Request, response: Response) -> None:
        expires = str(int(time.time()) + SESSION_SECONDS)
        response.set_cookie(
            SESSION_COOKIE,
            f"{expires}.{self._sign(expires)}",
            max_age=SESSION_SECONDS,
            path="/",
            httponly=True,
            samesite="lax",
            # Behind an HTTPS proxy the scheme is right only if uvicorn trusts the proxy
            # (FORWARDED_ALLOW_IPS). Plain HTTP on a home network must still work.
            secure=request.url.scheme == "https",
        )

    @staticmethod
    def _client(request: Request) -> str:
        return request.client.host if request.client else "unknown"

    # ── Responses ─────────────────────────────────────────────────────

    @staticmethod
    def _too_many() -> Response:
        return PlainTextResponse(
            "Too many failed sign-ins",
            status_code=429,
            headers={"Retry-After": str(int(_FAILURE_WINDOW))},
        )

    def _login_page(self, error: str = "", status_code: int = 200) -> Response:
        message = f'<p class="error" role="alert">{escape(error)}</p>' if error else ""
        return HTMLResponse(
            _LOGIN_HTML.replace("{{name}}", escape(self._app_name)).replace("{{error}}", message)
            .replace("{{source}}", SOURCE_URL),
            status_code=status_code,
            headers={"Cache-Control": "no-store"},
        )


# Self-contained: the main template is behind the login.
_LOGIN_HTML = """<!DOCTYPE html>
<html lang="en">
<head>
  <meta charset="UTF-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1.0, viewport-fit=cover" />
  <meta name="theme-color" content="#0c3328" />
  <meta name="apple-mobile-web-app-capable" content="yes" />
  <meta name="mobile-web-app-capable" content="yes" />
  <meta name="apple-mobile-web-app-title" content="{{name}}" />
  <link rel="manifest" href="/static/manifest.webmanifest" crossorigin="use-credentials" />
  <link rel="icon" href="/static/icons/icon.svg" type="image/svg+xml" />
  <link rel="apple-touch-icon" href="/static/icons/icon-180.png" />
  <title>Sign in · {{name}}</title>
  <style>
    @font-face { font-family: "Geist"; src: url("/static/fonts/geist-latin-wght-normal.woff2") format("woff2"); font-weight: 100 900; font-display: swap; }
    @font-face { font-family: "Newsreader Display"; src: url("/static/fonts/newsreader-display-latin.woff2") format("woff2"); font-weight: 400 600; font-display: swap; }
    * { box-sizing: border-box; margin: 0; }
    body { min-height: 100vh; min-height: 100dvh; display: grid; place-items: center; padding: 24px; overflow: hidden;
           background: linear-gradient(160deg, #14513f, #0c3328); color: #f6f1e2;
           font-family: "Geist", system-ui, -apple-system, "Segoe UI", sans-serif; }
    body::before { content: ""; position: fixed; inset: 50% auto auto 50%; width: 900px; height: 900px; translate: -50% -50%;
                   background: url("/static/guilloche.svg") center / contain no-repeat; opacity: 0.16; }
    form { position: relative; width: 100%; max-width: 360px; display: grid; gap: 18px; padding: 32px 28px;
           background: #fff; color: #13201b; border-radius: 18px; box-shadow: 0 24px 60px rgba(0,0,0,0.35); }
    img { width: 52px; height: 52px; border-radius: 13px; }
    h1 { font-family: "Newsreader Display", Georgia, serif; font-size: 1.9rem; font-weight: 500; line-height: 1.1; letter-spacing: -0.015em; }
    label { display: grid; gap: 6px; font-size: 0.9rem; font-weight: 500; }
    input { font: inherit; font-weight: 400; font-size: 1rem; padding: 11px 12px; border-radius: 9px; color: inherit;
            background: #fff; border: 1px solid #bfcac4; }
    button { font: inherit; font-weight: 600; padding: 13px; border: 0; border-radius: 9px;
             background: #14523e; color: #fff; cursor: pointer; }
    button:hover { background: #0e3f2f; }
    input:focus-visible, button:focus-visible { outline: 2px solid #14523e; outline-offset: 2px; }
    .error { color: #b8332a; font-size: 0.92rem; }
    .legal { color: #5a6a63; font-size: 0.8rem; text-align: center; } .legal a { color: #14523e; }
  </style>
</head>
<body>
  <form method="post" action="/login">
    <img src="/static/icons/icon-180.png" alt="" />
    <h1>Sign in to {{name}}</h1>
    {{error}}
    <label>Username
      <input name="username" autocomplete="username" autocapitalize="none" autocorrect="off" required autofocus />
    </label>
    <label>Password
      <input name="password" type="password" autocomplete="current-password" required />
    </label>
    <button type="submit">Sign in</button>
    <p class="legal"><a href="{{source}}" target="_blank" rel="noopener noreferrer">Source code</a> (AGPL-3.0)</p>
  </form>
</body>
</html>
"""
