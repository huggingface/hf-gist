"""Browser sessions and remote bearer identity, with no network access."""

import hashlib
from types import SimpleNamespace
from typing import Annotated
from unittest.mock import AsyncMock

import httpx2
import pytest
from authlib.integrations.starlette_client import OAuthError
from fastapi import Depends, FastAPI
from fastapi.responses import RedirectResponse
from fastapi.testclient import TestClient

from gist.auth import Auth

BASE = "https://testserver"


@pytest.fixture
def auth_app(monkeypatch):
    monkeypatch.delenv("SPACE_ID", raising=False)
    monkeypatch.setenv("GIST_ALLOWLIST", "alice, bob")
    monkeypatch.setenv("OAUTH_CLIENT_ID", "test")
    app = FastAPI()
    auth = Auth(app, BASE)

    @app.post("/write")
    async def write(owner: Annotated[str, Depends(auth.required)]):
        return {"owner": owner}

    return app, auth


def test_browser_session_survives_failed_sign_in(auth_app):
    app, auth = auth_app
    auth.hf.authorize_access_token = AsyncMock(return_value={"access_token": "opaque"})
    auth.hf.userinfo = AsyncMock(return_value={"preferred_username": "alice"})
    with TestClient(app, base_url=BASE, follow_redirects=False) as client:
        login = client.get("/login/callback")
        assert login.status_code == 303
        cookie = login.headers["set-cookie"].lower()
        assert all(flag in cookie for flag in ("httponly", "secure", "samesite=lax"))
        auth.hf.authorize_redirect = AsyncMock(return_value=RedirectResponse("/oauth"))
        assert client.get("/login?target=/new").status_code == 307
        assert client.get("/api/me").json() == {"owner": "alice"}

        auth.hf.authorize_access_token.side_effect = OAuthError("cancelled")
        assert client.get("/login/callback?error=access_denied").status_code == 401
        assert client.get("/api/me").json() == {"owner": "alice"}

        # Explicitly malformed bearer credentials never fall back to the cookie.
        assert client.post("/write", headers={"Authorization": ""}).status_code == 401
        assert (
            client.get("/api/me", headers={"Authorization": "Basic x"}).status_code
            == 401
        )
        assert client.post("/write", headers={"X-HF-Gist": "1"}).json() == {
            "owner": "alice"
        }

        # Only a successful, allowed login replaces the signed-in identity.
        auth.hf.authorize_access_token.side_effect = None
        auth.hf.userinfo.return_value = {"preferred_username": []}
        assert client.get("/login/callback").status_code == 403
        assert client.get("/api/me").json() == {"owner": "alice"}
        auth.hf.userinfo.return_value = {"preferred_username": "bob"}
        client.get("/login", params={"target": "https://example.org"})
        login = client.get("/login/callback")
        assert login.headers["location"] == "/"
        assert client.get("/api/me").json() == {"owner": "bob"}


@pytest.mark.parametrize(
    ("response", "status"),
    [
        (httpx2.Response(200, content=b"truncated"), 503),
        (httpx2.Response(200, json=[]), 503),
        (httpx2.Response(200, json={"type": "user", "name": []}), 403),
        (httpx2.Response(200, json={"type": "org", "name": "alice"}), 403),
        (httpx2.Response(403), 401),
        (httpx2.Response(429), 429),
        (httpx2.Response(500), 503),
    ],
)
def test_bearer_rejects_failed_and_malformed_identity(
    auth_app, monkeypatch, response, status
):
    app, auth = auth_app
    remote = AsyncMock(return_value=response)
    monkeypatch.setattr(httpx2.AsyncClient, "get", remote)
    with TestClient(app, base_url=BASE) as client:
        result = client.get("/api/me", headers={"Authorization": "Bearer opaque"})
        assert result.status_code == status
        assert not auth.verified
        remote.assert_awaited_once_with(
            "https://huggingface.co/api/whoami-v2",
            headers={"Authorization": "Bearer opaque"},
        )


def test_bearer_cache_uses_digest_and_expires(auth_app, monkeypatch):
    app, auth = auth_app
    remote = AsyncMock(
        return_value=httpx2.Response(200, json={"type": "user", "name": "alice"})
    )
    monkeypatch.setattr(httpx2.AsyncClient, "get", remote)
    now = SimpleNamespace(seconds=100)
    monkeypatch.setattr(
        "gist.auth.time", SimpleNamespace(monotonic=lambda: now.seconds)
    )
    headers = {"Authorization": "Bearer opaque"}
    with TestClient(app, base_url=BASE) as client:
        assert client.post("/write", headers=headers).json() == {"owner": "alice"}
        now.seconds += 59
        assert client.post("/write", headers=headers).json() == {"owner": "alice"}
        assert remote.await_count == 1
        assert list(auth.verified) == [hashlib.sha256(b"opaque").digest()]
        now.seconds += 1
        assert client.post("/write", headers=headers).json() == {"owner": "alice"}
        assert remote.await_count == 2
