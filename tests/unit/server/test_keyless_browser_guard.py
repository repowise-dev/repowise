"""A keyless loopback server answers its own UI and local tools, not other pages."""

from __future__ import annotations

import pytest
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from httpx import ASGITransport, AsyncClient

import repowise.server.deps as deps_mod
from repowise.server.app import _KeylessBrowserGuard, create_app

_EVIL = "https://evil.example"


def _guarded_app(allowed: frozenset[str] = frozenset()) -> FastAPI:
    app = FastAPI()

    @app.get("/api/repos")
    async def repos() -> list[str]:
        return ["secret"]

    @app.patch("/api/providers/active")
    async def provider() -> dict[str, bool]:
        return {"ok": True}

    app.add_middleware(CORSMiddleware, allow_origins=["*"], allow_methods=["*"])
    app.add_middleware(_KeylessBrowserGuard, allowed_origins=allowed)
    return app


async def _call(app, method, path, headers, peer="127.0.0.1"):
    transport = ASGITransport(app=app, client=(peer, 50000))
    async with AsyncClient(transport=transport, base_url="http://127.0.0.1:7337") as c:
        return await c.request(method, path, headers=headers)


@pytest.fixture(autouse=True)
def _ui_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("REPOWISE_UI_PORT", "3000")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "headers"),
    [
        # The reported read: a cross-origin fetch from any page.
        ("GET", {"Origin": _EVIL, "Sec-Fetch-Site": "cross-site"}),
        # A browser that sends Origin but no Fetch Metadata.
        ("GET", {"Origin": _EVIL}),
        # The preflight for the reported provider change.
        (
            "OPTIONS",
            {"Origin": _EVIL, "Access-Control-Request-Method": "PATCH"},
        ),
        # A no-cors load (img, script) carries no Origin.
        ("GET", {"Sec-Fetch-Site": "cross-site"}),
        # Another local dev server is the same site, not this UI.
        ("PATCH", {"Origin": "http://localhost:5173", "Sec-Fetch-Site": "same-site"}),
        ("PATCH", {"Origin": "null"}),
        # DNS rebinding straight to the API port.
        ("GET", {"Host": "rebound.example:7337", "Sec-Fetch-Site": "same-origin"}),
        # DNS rebinding to the UI port: its proxy rewrites Host, not X-Forwarded-Host.
        (
            "GET",
            {"X-Forwarded-Host": "rebound.example:3000", "Sec-Fetch-Site": "same-origin"},
        ),
        # A browser sends no Fetch Metadata to a plain-http origin and no Origin
        # on a same-origin GET, so a rebound name arrives with no browser header:
        # straight to the API port, through the UI's proxy, and as the UI's
        # server-rendered read (which names the reader's Host the same way).
        ("GET", {"Host": "rebound.example:7337"}),
        ("GET", {"X-Forwarded-Host": "rebound.example:3000"}),
        ("PATCH", {"Host": "rebound.example:7337"}),
        # A malformed Host is not a loopback one.
        ("GET", {"Host": "localhost:notaport"}),
        # Names a resolver may send to loopback are still names: refused.
        ("GET", {"Host": "localhost.:7337"}),
        ("GET", {"Host": "app.localhost:7337"}),
        # A comma list is not one host.
        ("GET", {"X-Forwarded-Host": "localhost:3000, rebound.example:3000"}),
    ],
)
async def test_other_pages_are_refused(method: str, headers: dict[str, str]) -> None:
    path = "/api/providers/active" if method != "GET" else "/api/repos"
    resp = await _call(_guarded_app(), method, path, headers)
    assert resp.status_code == 403
    assert "REPOWISE_API_KEY" in resp.json()["detail"]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "headers"),
    [
        # CLI, VS Code extension, scripts: no browser headers.
        ("GET", {}),
        ("PATCH", {}),
        # The UI through its proxy: same-origin read, then a write with Origin.
        ("GET", {"Sec-Fetch-Site": "same-origin", "X-Forwarded-Host": "localhost:3000"}),
        ("PATCH", {"Origin": "http://localhost:3000", "Sec-Fetch-Site": "same-origin"}),
        # The API's own origin, and a URL typed into the address bar.
        ("PATCH", {"Origin": "http://127.0.0.1:7337"}),
        ("GET", {"Sec-Fetch-Site": "none"}),
        # Tools on this machine by name or address, the wildcard address a wide
        # bind prints included: an address literal cannot be rebound.
        ("GET", {"Host": "localhost:7337"}),
        ("GET", {"Host": "[::1]:7337"}),
        ("GET", {"Host": "0.0.0.0:7337"}),
        ("GET", {"Host": "LOCALHOST:7337"}),
        ("GET", {"Host": "[::ffff:127.0.0.1]:7337"}),
        # The UI's server-rendered reads for a reader on loopback.
        ("GET", {"Host": "localhost:7337", "X-Forwarded-Host": "localhost:3000"}),
        ("GET", {"Host": "localhost:7337", "X-Forwarded-Host": "127.0.0.1:3000"}),
    ],
)
async def test_own_ui_and_tools_are_served(method: str, headers: dict[str, str]) -> None:
    path = "/api/providers/active" if method != "GET" else "/api/repos"
    resp = await _call(_guarded_app(), method, path, headers)
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_an_origin_the_operator_listed_is_served() -> None:
    app = _guarded_app(allowed=frozenset({"https://dash.example"}))
    headers = {"Origin": "https://dash.example", "Sec-Fetch-Site": "cross-site"}
    assert (await _call(app, "GET", "/api/repos", headers)).status_code == 200


@pytest.mark.asyncio
async def test_the_guard_steps_aside_when_a_key_decides(monkeypatch) -> None:
    headers = {"Origin": _EVIL, "Sec-Fetch-Site": "cross-site"}
    # A remote peer on a keyless server is refused by verify_api_key instead.
    assert (
        await _call(_guarded_app(), "GET", "/api/repos", headers, peer="10.0.0.5")
    ).status_code == 200
    monkeypatch.setattr(deps_mod, "_API_KEY", "test-secret-key")
    assert (await _call(_guarded_app(), "GET", "/api/repos", headers)).status_code == 200


def test_create_app_puts_the_guard_outside_cors(monkeypatch) -> None:
    monkeypatch.delenv("REPOWISE_CORS_ORIGINS", raising=False)
    classes = [m.cls for m in create_app().user_middleware]
    assert classes[0] is _KeylessBrowserGuard
    assert classes.index(_KeylessBrowserGuard) < classes.index(CORSMiddleware)


@pytest.mark.asyncio
async def test_a_request_without_host_is_refused() -> None:
    """HTTP/1.1 always names a Host; one that names none cannot be vouched for."""
    sent: list[dict] = []

    async def send(message: dict) -> None:
        sent.append(message)

    async def receive() -> dict:
        return {"type": "http.request", "body": b"", "more_body": False}

    scope = {
        "type": "http",
        "method": "GET",
        "path": "/api/repos",
        "raw_path": b"/api/repos",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 50000),
        "server": ("127.0.0.1", 7337),
        "scheme": "http",
        "root_path": "",
    }
    await _guarded_app()(scope, receive, send)
    assert sent[0]["status"] == 403
