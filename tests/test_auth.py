"""Login, session cookie, cross-site protection and the start-up check."""

import base64
import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from uvicorn.middleware.proxy_headers import ProxyHeadersMiddleware

from investapp import auth
from investapp.app import create_app
from investapp.auth import SESSION_COOKIE, AuthConfigError
from investapp.config import get_settings

USER, PASSWORD = "owner", "pässword-für-tests"
HTML = {"accept": "text/html"}


def _app(monkeypatch, tmp_path, username=USER, password=PASSWORD, **env):
    monkeypatch.setenv("INVESTAPP_DATABASE_PATH", str(tmp_path / "auth.db"))
    monkeypatch.setenv("INVESTAPP_ENV", "development")
    monkeypatch.setenv("INVESTAPP_WEB_HOST", "127.0.0.1")
    monkeypatch.setenv("INVESTAPP_AUTH_USERNAME", username)
    monkeypatch.setenv("INVESTAPP_AUTH_PASSWORD", password)
    for key, value in env.items():
        monkeypatch.setenv(key, value)
    get_settings.cache_clear()
    return create_app()


@pytest.fixture()
def client(monkeypatch, tmp_path) -> TestClient:
    return TestClient(_app(monkeypatch, tmp_path), follow_redirects=False)


def _login(client, password=PASSWORD, **kwargs):
    return client.post("/login", data={"username": USER, "password": password}, **kwargs)


def _basic(password=PASSWORD):
    return {"Authorization": "Basic " + base64.b64encode(f"{USER}:{password}".encode()).decode()}


def test_every_route_needs_the_login(client):
    public = {"/health", "/login"}
    checked = 0
    for path, operations in client.app.openapi()["paths"].items():
        url = re.sub(r"\{[^}]+\}", "1", path)
        for method in operations:
            if url in public:
                continue
            assert client.request(method, url).status_code == 401, (method, path)
            checked += 1
    assert checked > 40
    for url in ("/docs", "/redoc", "/openapi.json", "/logout", "/nope"):
        assert client.get(url).status_code == 401, url


def test_public_paths_and_page_redirect(client):
    assert client.get("/health").status_code == 200
    assert client.get("/static/manifest.webmanifest").status_code == 200
    # Traversal through the public prefix must not reach anything else.
    assert client.get("/static/%2e%2e/config.py").status_code == 404
    response = client.get("/", headers=HTML)
    assert (response.status_code, response.headers["location"]) == (303, "/login")
    assert 'name="password"' in client.get("/login").text


def test_login_cookie_and_logout(client):
    response = _login(client)
    assert (response.status_code, response.headers["location"]) == (303, "/")
    cookie = response.headers["set-cookie"].lower()
    assert "httponly" in cookie and "samesite=lax" in cookie and "secure" not in cookie
    assert client.get("/api/config/").status_code == 200
    assert client.get("/login").headers["location"] == "/"
    assert client.post("/logout").headers["location"] == "/login"
    assert client.get("/api/config/").status_code == 401


def test_cookie_is_secure_over_https(monkeypatch, tmp_path):
    client = TestClient(
        _app(monkeypatch, tmp_path), base_url="https://testserver", follow_redirects=False
    )
    assert "secure" in _login(client).headers["set-cookie"].lower()


def test_session_survives_restart_but_not_a_new_password(monkeypatch, tmp_path):
    cookie = _login(TestClient(_app(monkeypatch, tmp_path), follow_redirects=False)).cookies[
        SESSION_COOKIE
    ]
    for password, status in ((PASSWORD, 200), ("another-password", 401)):
        client = TestClient(_app(monkeypatch, tmp_path, password=password))
        client.cookies.set(SESSION_COOKIE, cookie)
        assert client.get("/api/config/").status_code == status


def test_forged_and_expired_sessions_are_refused(client, monkeypatch):
    cookie = _login(client).cookies[SESSION_COOKIE]
    expires, _, signature = cookie.partition(".")
    for bad in ("x", ".", f"{int(expires) + 1}.{signature}", f"{expires}.{'0' * 64}"):
        client.cookies.clear()
        client.cookies.set(SESSION_COOKIE, bad)
        assert client.get("/api/config/").status_code == 401, bad
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, cookie)
    real = auth.time.time
    monkeypatch.setattr(auth.time, "time", lambda: real() + auth.SESSION_SECONDS * 0.6)
    assert SESSION_COOKIE in client.get("/api/config/").headers["set-cookie"]  # renewed
    monkeypatch.setattr(auth.time, "time", lambda: real() + auth.SESSION_SECONDS + 5)
    client.cookies.clear()
    client.cookies.set(SESSION_COOKIE, cookie)
    assert client.get("/api/config/").status_code == 401


def test_basic_auth_works_for_scripts(client):
    assert client.get("/api/config/", headers=_basic()).status_code == 200
    assert client.get("/api/config/", headers=_basic("wrong")).status_code == 401
    assert client.get("/api/config/", headers={"Authorization": "Basic !"}).status_code == 401


def test_repeated_failures_are_blocked(client, monkeypatch):
    for i in range(auth._MAX_FAILURES):
        response = _login(client, "wrong") if i % 2 else client.get("/", headers=_basic("wrong"))
        assert response.status_code == 401
    assert _login(client).status_code == 429
    assert client.get("/api/config/", headers=_basic()).status_code == 429
    real = auth.time.monotonic
    monkeypatch.setattr(auth.time, "monotonic", lambda: real() + auth._FAILURE_WINDOW + 1)
    assert _login(client).status_code == 303


def test_invented_forwarded_addresses_do_not_avoid_the_limit(monkeypatch, tmp_path):
    """Behind the compose file's proxy setting, a visitor's own X-Forwarded-For entry is ignored."""
    compose = (Path(__file__).parent.parent / "docker-compose.yml").read_text(encoding="utf-8")
    trusted = re.search(r'FORWARDED_ALLOW_IPS: "([^"]+)"', compose)[1]
    app = ProxyHeadersMiddleware(_app(monkeypatch, tmp_path), trusted_hosts=trusted)
    client = TestClient(app, client=("172.18.0.1", 5000), follow_redirects=False)

    def attempt(i, visitor, password="wrong"):
        # The proxy appends the real address to whatever the visitor sent.
        return _login(client, password, headers={"X-Forwarded-For": f"203.0.113.{i}, {visitor}"})

    for i in range(auth._MAX_FAILURES):
        assert attempt(i, "198.51.100.7").status_code == 401
    assert attempt(99, "198.51.100.7", PASSWORD).status_code == 429
    assert attempt(99, "198.51.100.8", PASSWORD).status_code == 303


@pytest.mark.parametrize("username,password", [(USER, PASSWORD), ("", "")])
def test_requests_from_other_sites_are_refused(monkeypatch, tmp_path, username, password):
    client = TestClient(_app(monkeypatch, tmp_path, username, password), follow_redirects=False)
    if username:
        _login(client)
    url, body = "/api/config/", {"market_provider": "demo"}
    for headers in (
        {"sec-fetch-site": "cross-site"},
        {"sec-fetch-site": "same-site"},
        {"origin": "https://evil.example"},
        {"origin": "null"},
    ):
        assert client.post(url, json=body, headers=headers).status_code == 403, headers
    for headers in ({}, {"sec-fetch-site": "same-origin"}, {"origin": "http://testserver"}):
        assert client.post(url, json=body, headers=headers).status_code == 200, headers
    assert client.get(url, headers={"sec-fetch-site": "cross-site"}).status_code == 200


def test_pages_cannot_be_framed(client):
    assert client.get("/login").headers["x-frame-options"] == "DENY"


def test_no_login_configured_stays_open(monkeypatch, tmp_path):
    client = TestClient(_app(monkeypatch, tmp_path, "", ""), follow_redirects=False)
    assert client.get("/api/config/").status_code == 200
    assert client.get("/login").headers["location"] == "/"


@pytest.mark.parametrize("username,password,environment", [
    ("", "", "production"),
    ("", "", " Production "),
    (USER, "", "development"),
    ("", PASSWORD, "development"),
])
def test_unsafe_settings_stop_the_start(monkeypatch, tmp_path, username, password, environment):
    with pytest.raises(AuthConfigError):
        _app(monkeypatch, tmp_path, username, password, INVESTAPP_ENV=environment)


def test_open_network_without_login_warns(monkeypatch, tmp_path, caplog):
    _app(monkeypatch, tmp_path, "", "", INVESTAPP_WEB_HOST="0.0.0.0")
    assert "without a login" in caplog.text


def test_sign_out_only_shown_with_a_login(client, monkeypatch, tmp_path):
    _login(client)
    assert client.get("/").text.count('action="/logout"') == 2
    open_client = TestClient(_app(monkeypatch, tmp_path / "open", "", ""))
    assert 'action="/logout"' not in open_client.get("/").text
