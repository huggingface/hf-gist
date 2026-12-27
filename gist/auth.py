"""Only HF verifies identity. Never persist access tokens in a session or on disk."""

import hashlib
import os
import re
import secrets
import time

import httpx2 as httpx
from authlib.integrations.starlette_client import OAuth, OAuthError
from fastapi import FastAPI, HTTPException, Request
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import RedirectResponse

AGENT_PREFIX = "hfg_mcp_"


class Auth:
    def __init__(self, app: FastAPI, base_url: str, *, multi_host: bool = False):
        self.base_url = base_url
        self.allowed = {
            s.strip() for s in os.getenv("GIST_ALLOWLIST", "").split(",") if s.strip()
        }
        self.verified = {}
        if os.getenv("SPACE_ID") and not self.allowed:
            raise RuntimeError(
                "Set GIST_ALLOWLIST to a comma-separated list of HF usernames."
            )
        secret = os.environ.get("SPACE_SIGNING_SECRET")
        if os.getenv("SPACE_ID") and not secret:
            raise RuntimeError("SPACE_SIGNING_SECRET is required")
        self.secret = secret or secrets.token_urlsafe(48)
        app.add_middleware(
            SessionMiddleware,
            secret_key=self.secret,
            max_age=8 * 3600,
            https_only=base_url.startswith("https:"),
            session_cookie="hf_gist",
            same_site="lax",
        )
        client_id = os.getenv("OAUTH_CLIENT_ID")
        self.hf = OAuth().register(
            name="hf",
            client_id=client_id,
            client_secret=os.getenv("OAUTH_CLIENT_SECRET"),
            server_metadata_url="https://huggingface.co/.well-known/openid-configuration",
            client_kwargs={"scope": "openid profile", "code_challenge_method": "S256"},
        )

        @app.get("/login")
        @app.get("/login/start")
        async def login(request: Request, target: str = "/"):
            if not client_id:
                raise HTTPException(503, "HF sign-in is not configured on this host.")
            if not re.fullmatch(
                r"/new|/g/[a-f0-9]{32}/edit|/oauth/device|/oauth/consent/[a-f0-9]{32}",
                target,
            ):
                target = "/"
            # Set OAuth state only on the callback origin. A distinct path keeps
            # this to one hop even when the proxy rewrites the Host header.
            if multi_host and request.url.path == "/login":
                query = "?target=" + target if target != "/" else ""
                return RedirectResponse(base_url + "/login/start" + query)
            # Starting or failing sign-in must not log out an existing session.
            request.session.pop("target", None)
            if target != "/":
                request.session["target"] = target
            try:
                return await self.hf.authorize_redirect(
                    request, base_url + "/login/callback"
                )
            except (httpx.HTTPError, ValueError):
                raise HTTPException(
                    503, "HF sign-in is unavailable. Please try again."
                ) from None

        @app.get("/login/callback")
        async def callback(request: Request):
            target = request.session.get("target", "/")
            try:
                token = await self.hf.authorize_access_token(request)
                profile = await self.hf.userinfo(token=token)
            except (httpx.HTTPError, ValueError):
                raise HTTPException(
                    503, "HF sign-in is unavailable. Please try again."
                ) from None
            except OAuthError:
                raise HTTPException(
                    401, "Sign-in expired or cancelled. Please try again."
                ) from None
            identity = token.get("userinfo")
            if identity and identity.get("sub") != profile.get("sub"):
                raise HTTPException(
                    401, "The HF profile does not match the signed identity."
                )
            owner = self.check(profile.get("preferred_username"))
            request.session.clear()
            request.session.update(owner=owner, expires=time.time() + 8 * 3600)
            return RedirectResponse(target, status_code=303)

        @app.post("/logout")
        async def logout(request: Request):
            self.check_origin(request)
            request.session.clear()
            return {"ok": True}

        @app.get("/api/me")
        async def me(request: Request):
            return {"owner": await self.optional(request)}

    def check(self, owner):
        if not isinstance(owner, str) or owner not in self.allowed:
            raise HTTPException(
                403, "This HF account isn't on the publishing allowlist."
            )
        return owner

    async def bearer(self, authorization: str | None):
        if authorization is None:
            return None
        scheme, _, token = authorization.partition(" ")
        if (
            scheme.lower() != "bearer"
            or not token
            or token.startswith(AGENT_PREFIX)
            or not token.isascii()
            or not token.isprintable()
            or " " in token
        ):
            raise HTTPException(401, "Expected a Hugging Face bearer token.")
        key = hashlib.sha256(token.encode()).digest()
        cached = self.verified.get(key)
        if cached and time.monotonic() < cached[0]:
            return self.check(cached[1])
        try:
            async with httpx.AsyncClient(timeout=6) as client:
                r = await client.get(
                    "https://huggingface.co/api/whoami-v2",
                    headers={"Authorization": "Bearer " + token},
                )
        except httpx.HTTPError:
            raise HTTPException(503, "Hub identity service not available.") from None
        if r.status_code in {401, 403}:
            raise HTTPException(401, "Invalid Hugging Face token.")
        if r.status_code == 429:
            raise HTTPException(429, "Hub rate limit reached. Retry shortly.")
        if r.status_code != 200:
            raise HTTPException(503, "Hub identity service not available.")
        try:
            user = r.json()
        except ValueError:
            raise HTTPException(503, "Hub identity service not available.") from None
        if not isinstance(user, dict):
            raise HTTPException(503, "Hub identity service not available.")
        owner = self.check(user.get("name") if user.get("type") == "user" else None)
        if len(self.verified) >= 128:
            self.verified.pop(next(iter(self.verified)))
        self.verified[key] = (time.monotonic() + 60, owner)
        return owner

    def check_origin(self, request: Request):
        # The Space proxy answers CORS preflights itself.
        if request.headers.get("origin", self.base_url) != self.base_url:
            raise HTTPException(403, "Use the hf-gist site to make changes.")
        if request.headers.get("x-hf-gist") != "1":
            raise HTTPException(403, "Missing X-HF-Gist header.")

    async def optional(self, request: Request):
        authorization = request.headers.get("authorization")
        if authorization is not None:
            return await self.bearer(authorization)
        return self.session_owner(request)

    def session_owner(self, request):
        owner = request.session.get("owner")
        if owner in self.allowed and request.session.get("expires", 0) > time.time():
            return owner
        return None

    async def required(self, request: Request) -> str:
        if request.method != "GET" and "authorization" not in request.headers:
            self.check_origin(request)
        owner = await self.optional(request)
        if not owner:
            raise HTTPException(401, "Sign in with Hugging Face to publish.")
        return owner
