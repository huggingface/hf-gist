"""OAuth for native MCP clients. HF authenticates the browser, not the agent.

One process owns the outstanding approvals, single-use codes and MCP-only grants.
No Hub credential crosses the browser/agent boundary or goes into the bucket.
"""

import asyncio
import hashlib
import json
import re
import secrets
from dataclasses import dataclass
from time import monotonic
from urllib.parse import parse_qsl, urlencode

import httpx
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from cachetools import TLRUCache, TTLCache
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse
from itsdangerous import BadData, URLSafeSerializer

from . import cimd
from .access import Viewer
from .auth import AGENT_PREFIX, Auth

LIFETIME = 8 * 3600
MAX_GRANTS_PER_USER = 32
DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEVICE_TTL = 300
POLL_INTERVAL = 2
_LOOPBACK = re.compile(
    r"http://(127\.0\.0\.1|localhost|\[::1\])(?::([1-9][0-9]{0,4}))?(/[-a-zA-Z0-9_./~]{0,200})"
)


def _callback(uri):
    if not isinstance(uri, str):
        return None
    match = _LOOPBACK.fullmatch(uri)
    if not match or int(match[2] or 80) > 65535 or {".", ".."} & set(uri.split("/")):
        return None
    # RFC 8252: native apps may pick a fresh port for a loopback IP.
    # Keep localhost (a DNS name) exact, and bind the actual port at exchange.
    return uri if match[1] == "localhost" else (match[1], match[3])


def _valid_name(name):
    return (
        isinstance(name, str)
        and 1 <= len(name) <= 80
        and name.strip()
        and name.isprintable()
    )


@dataclass(frozen=True)
class Client:
    name: str
    redirects: list[str]
    grants: list[str]


def _metadata_client(client_id, data):
    """Only public native clients. Filter capabilities, never infer device support."""
    if not isinstance(data, dict) or data.get("client_id") != client_id:
        return None
    name = data.get("client_name", "Native MCP client")
    grants = data.get("grant_types", ["authorization_code"])
    responses = data.get("response_types", ["code"])
    uris = data.get("redirect_uris", [])
    if (
        not _valid_name(name)
        or data.get("application_type", "native") != "native"
        or data.get("scope", "gist") != "gist"
        or {
            "client_secret",
            "client_secret_expires_at",
            "jwks",
            "jwks_uri",
            "software_statement",
        }
        & data.keys()
        or data.get("token_endpoint_auth_method", "none") != "none"
        or data.get("token_endpoint_auth_methods_supported", ["none"]) != ["none"]
        or not isinstance(grants, list)
        or not isinstance(responses, list)
        or not all(isinstance(item, str) and item for item in grants + responses)
        or "code" not in responses
        or not isinstance(uris, list)
        or len(uris) > 12
        or not all(map(_callback, uris))
        or ("authorization_code" in grants and not uris)
    ):
        return None
    supported = [g for g in ("authorization_code", DEVICE_GRANT) if g in grants]
    return Client(name, uris, supported) if supported else None


def _unexpected_auth(request, form):
    # CIMD clients have auth method "none". Do not silently ignore credentials.
    return form.get("client_id", "").startswith("https://") and (
        "authorization" in request.headers
        or {"client_secret", "client_assertion", "client_assertion_type"} & form.keys()
    )


def _digest(value):
    return hashlib.sha256(value.encode()).digest()


def _error(error):
    return JSONResponse({"error": error}, status_code=400)


async def _body(request, *, registration=False):
    """Small JSON registration or URL-encoded grant, never multipart uploads."""
    expected = (
        "application/json" if registration else "application/x-www-form-urlencoded"
    )
    if request.headers.get("content-type", "").partition(";")[0].lower() != expected:
        return {}
    raw = bytearray()
    async for chunk in request.stream():
        if len(raw) + len(chunk) > 16384:
            return {}
        raw.extend(chunk)
    try:
        text = raw.decode()
        if registration:
            data = json.loads(text)
            return data if isinstance(data, dict) else {}
        pairs = parse_qsl(text, keep_blank_values=True, max_num_fields=32)
        if len(pairs) == len(dict(pairs)):
            return dict(pairs)
    except (ValueError, RecursionError):
        pass
    return {}


@dataclass(frozen=True)
class Approval:
    client_id: str
    client_name: str
    redirect_uri: str
    state: str
    challenge: str


@dataclass
class Device:
    client_id: str
    client_name: str
    ticket: str
    user_code: str
    viewer: Viewer | None = None
    denied: bool = False
    next_poll: float = 0
    interval: int = POLL_INTERVAL

    @property
    def pending(self):
        return self.viewer is None and not self.denied


class AgentOAuth:
    def __init__(self, app: FastAPI, auth: Auth, page):
        self.auth = auth
        self.page = page
        self.issuer = auth.base_url
        self.resource = self.issuer + "/mcp"
        # Public registrations are signed, not stored. Reuse them after restarts
        # without accepting unbounded writes from anonymous clients.
        self.clients = URLSafeSerializer(auth.secret, salt="mcp-client:" + self.issuer)
        self.documents = TLRUCache(
            maxsize=128, ttu=lambda key, item, now: now + item[1]
        )
        self.fetch_slots = asyncio.Semaphore(4)
        self.pending = TTLCache(maxsize=512, ttl=600)
        self.devices = TTLCache(maxsize=256, ttl=DEVICE_TTL, timer=monotonic)
        self.failures = TTLCache(maxsize=512, ttl=DEVICE_TTL, timer=monotonic)
        self.codes = TTLCache(maxsize=256, ttl=60)
        self.tokens = TTLCache(maxsize=1024, ttl=LIFETIME)

        app.get("/.well-known/oauth-protected-resource/mcp")(self.resource_metadata)
        app.get("/.well-known/oauth-protected-resource")(self.resource_metadata)
        app.get("/.well-known/oauth-authorization-server")(self.metadata)
        app.post("/register")(self.register)
        app.post("/device_authorization")(self.device_authorization)
        app.get("/oauth/device")(self.enter_code)
        app.post("/oauth/device")(self.verify_code)
        app.get("/authorize")(self.authorize)
        app.get("/oauth/consent/{ticket}")(self.consent)
        app.post("/oauth/consent")(self.decide)
        app.post("/token")(self.token)
        app.post("/revoke")(self.revoke)
        app.post("/oauth/disconnect")(self.disconnect)

    async def resource_metadata(self):
        return {
            "resource": self.resource,
            "authorization_servers": [self.issuer],
            "bearer_methods_supported": ["header"],
            "scopes_supported": ["gist"],
        }

    async def metadata(self):
        return {
            "issuer": self.issuer,
            "authorization_endpoint": self.issuer + "/authorize",
            "device_authorization_endpoint": self.issuer + "/device_authorization",
            "token_endpoint": self.issuer + "/token",
            "client_id_metadata_document_supported": True,
            "registration_endpoint": self.issuer + "/register",
            "revocation_endpoint": self.issuer + "/revoke",
            "response_types_supported": ["code"],
            "grant_types_supported": ["authorization_code", DEVICE_GRANT],
            "token_endpoint_auth_methods_supported": ["none"],
            "code_challenge_methods_supported": ["S256"],
            "authorization_response_iss_parameter_supported": True,
            "scopes_supported": ["gist"],
        }

    async def register(self, request: Request):
        data = await _body(request, registration=True)
        grants = data.get("grant_types", ["authorization_code"])
        device = grants == [DEVICE_GRANT]
        # Only device registrations have an empty signed callback list.
        uris = data.get("redirect_uris", [])
        if device and uris != []:
            return _error("invalid_redirect_uri")
        if not device and (
            not isinstance(uris, list)
            or not 1 <= len(uris) <= 12
            or not all(map(_callback, uris))
        ):
            return _error("invalid_redirect_uri")
        name = data.get("client_name", "Native MCP client")
        responses = [] if device else ["code"]
        if (
            not _valid_name(name)
            or not isinstance(grants, list)
            or (
                not device
                and ("authorization_code" not in grants or DEVICE_GRANT in grants)
            )
            or data.get("response_types", responses) != responses
            or data.get("token_endpoint_auth_method", "none") != "none"
            or data.get("scope", "gist") != "gist"
        ):
            return _error("invalid_client_metadata")
        return JSONResponse(
            {
                "client_id": self.clients.dumps([name, uris, secrets.token_hex(8)]),
                "client_name": name,
                **({} if device else {"redirect_uris": uris}),
                "grant_types": [DEVICE_GRANT if device else "authorization_code"],
                "response_types": responses,
                "token_endpoint_auth_method": "none",
                "scope": "gist",
            },
            status_code=201,
        )

    async def _client(self, client_id):
        if not client_id.startswith("https://"):
            try:
                name, uris, _ = self.clients.loads(client_id)
            except BadData:
                return None
            return Client(name, uris, ["authorization_code" if uris else DEVICE_GRANT])

        cached = self.documents.get(client_id)
        if cached:
            return cached[0]
        # Fail closed instead of queuing unbounded anonymous fetches.
        if self.fetch_slots.locked():
            return None
        try:
            cimd.metadata_host(client_id)
            async with self.fetch_slots:
                data, ttl = await cimd.fetch_metadata(client_id)
            client = _metadata_client(client_id, data)
        except (ValueError, RecursionError, OSError, httpx.HTTPError):
            return None
        if client and ttl > 0:
            self.documents[client_id] = client, ttl
        return client

    async def device_authorization(self, request: Request):
        form = await _body(request)
        if _unexpected_auth(request, form):
            return _error("invalid_client")
        client_id = form.get("client_id", "")
        client = await self._client(client_id)
        if not client:
            return _error("invalid_client")
        if DEVICE_GRANT not in client.grants:
            return _error("unauthorized_client")
        if form.get("resource") != self.resource:
            return _error("invalid_target")
        if form.get("scope", "gist") != "gist":
            return _error("invalid_scope")

        # The browser only sees the short code and a random consent ticket.
        # Neither can be exchanged for a token. Keep one bounded, expiring
        # record per request, indexed by digest for the frequent poll path.
        used = {d.user_code for d in self.devices.values()}
        while True:
            code = "".join(secrets.choice("BCDFGHJKLMNPQRSTVWXZ") for _ in range(8))
            user_code = code[:4] + "-" + code[4:]
            if user_code not in used:
                break
        ticket = secrets.token_hex(16)
        device_code = secrets.token_urlsafe(32)
        self.devices[_digest(device_code)] = Device(
            client_id, client.name, ticket, user_code
        )
        return JSONResponse(
            {
                "device_code": device_code,
                "user_code": user_code,
                "verification_uri": self.issuer + "/oauth/device",
                "verification_uri_complete": self.issuer + "/oauth/consent/" + ticket,
                "expires_in": DEVICE_TTL,
                "interval": POLL_INTERVAL,
            },
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    async def enter_code(self, request: Request):
        viewer = self.auth.session_viewer(request)
        if not viewer or not viewer.memberships_fresh:
            return RedirectResponse("/login?target=/oauth/device", status_code=303)
        return self.page(request, "device", viewer)

    async def verify_code(self, request: Request):
        form = await _body(request)
        viewer = self.auth.session_viewer(request)
        if not viewer or request.headers.get("origin") != self.issuer:
            raise HTTPException(403, "Sign in to enter your agent code.")
        # Limit short-code guesses by verified identity, not proxy address or cookie.
        failures = self.failures.get(viewer.name, 0)
        if failures >= 10:
            raise HTTPException(429, "Too many attempts. Try again in five minutes.")
        code = form.get("user_code", "").strip().replace("-", "").upper()
        for d in self.devices.values():
            if d.pending and code == d.user_code.replace("-", ""):
                return RedirectResponse("/oauth/consent/" + d.ticket, status_code=303)
        self.failures[viewer.name] = failures + 1
        return self.page(request, "device", viewer, status=400, invalid=True)

    def _return(self, redirect, state, **result):
        if state:
            result["state"] = state
        result["iss"] = self.issuer
        return RedirectResponse(redirect + "?" + urlencode(result), status_code=303)

    async def authorize(self, request: Request):
        p = request.query_params
        client_id = p.get("client_id", "")
        redirect = p.get("redirect_uri", "")
        challenge = p.get("code_challenge", "")
        state = p.get("state", "")
        if len(p.multi_items()) != len(p) or len(client_id) > 5000 or len(state) > 1024:
            return _error("invalid_request")
        client = await self._client(client_id)
        if not client:
            return _error("invalid_client")
        if "authorization_code" not in client.grants:
            return _error("unauthorized_client")
        if _callback(redirect) not in map(_callback, client.redirects):
            return _error("invalid_request")
        if p.get("response_type") != "code":
            return self._return(redirect, state, error="unsupported_response_type")
        if p.get("code_challenge_method") != "S256" or not re.fullmatch(
            r"[A-Za-z0-9_-]{43}", challenge
        ):
            return self._return(redirect, state, error="invalid_request")
        if p.get("resource") != self.resource:
            return self._return(redirect, state, error="invalid_target")
        if p.get("scope", "gist") != "gist":
            return self._return(redirect, state, error="invalid_scope")
        ticket = secrets.token_hex(16)
        self.pending[ticket] = Approval(
            client_id, client.name, redirect, state, challenge
        )
        return RedirectResponse(f"/oauth/consent/{ticket}", status_code=303)

    def _approval(self, ticket):
        approval = self.pending.get(ticket)
        if approval:
            return approval
        for d in self.devices.values():
            if d.ticket == ticket and d.pending:
                return d
        raise HTTPException(
            400, "This authorization request expired. Reconnect your agent."
        )

    async def consent(self, request: Request, ticket: str):
        approval = self._approval(ticket)
        viewer = self.auth.session_viewer(request)
        if not viewer or not viewer.memberships_fresh:
            return RedirectResponse(
                "/login?target=/oauth/consent/" + ticket, status_code=303
            )
        nonce = secrets.token_urlsafe(32)
        request.session["consent"] = {
            "ticket": ticket,
            "nonce": nonce,
            "publisher": viewer.publisher,
        }
        return self.page(
            request,
            "consent",
            viewer,
            nonce=nonce,
            approval=approval,
            metadata_host=cimd.metadata_host(approval.client_id)
            if approval.client_id.startswith("https://")
            else None,
        )

    async def decide(self, request: Request):
        form = await _body(request)
        viewer = self.auth.session_viewer(request)
        consent = request.session.get("consent")
        if (
            not viewer
            or request.headers.get("origin") != self.issuer
            or not isinstance(consent, dict)
            or form.get("nonce") != consent["nonce"]
            or viewer.publisher != consent["publisher"]
            or form.get("decision") not in {"allow", "deny"}
        ):
            raise HTTPException(403, "Invalid approval. Reconnect your agent.")
        request.session.pop("consent")
        ticket = consent["ticket"]
        approval = self._approval(ticket)
        if form["decision"] == "allow" and not viewer.memberships_fresh:
            return RedirectResponse(
                "/login?target=/oauth/consent/" + ticket, status_code=303
            )
        if isinstance(approval, Device):
            approval.denied = form["decision"] == "deny"
            if not approval.denied:
                approval.viewer = viewer
            return self.page(request, "device", viewer, decision=form["decision"])
        self.pending.pop(ticket, None)
        if form["decision"] == "deny":
            return self._return(
                approval.redirect_uri, approval.state, error="access_denied"
            )
        code = secrets.token_urlsafe(32)
        self.codes[_digest(code)] = (viewer, approval)
        return self._return(approval.redirect_uri, approval.state, code=code)

    def _same_role(self, viewer: Viewer) -> bool:
        # Never promote a read-only approval or accept a revoked publisher grant.
        return viewer.publisher == (viewer.name in self.auth.allowed)

    async def token(self, request: Request):
        form = await _body(request)
        if _unexpected_auth(request, form):
            return _error("invalid_client")
        if form.get("grant_type") == DEVICE_GRANT:
            return self._poll(form)
        if form.get("grant_type") != "authorization_code":
            return _error("unsupported_grant_type")
        if form.get("resource") != self.resource:
            return _error("invalid_target")
        grant = self.codes.pop(_digest(form.get("code", "")), None)
        if not grant:
            return _error("invalid_grant")
        viewer, approval = grant
        verifier = form.get("code_verifier", "")
        if (
            not self._same_role(viewer)
            or form.get("client_id") != approval.client_id
            or form.get("redirect_uri") != approval.redirect_uri
            or not re.fullmatch(r"[A-Za-z0-9._~-]{43,128}", verifier)
            or not secrets.compare_digest(
                create_s256_code_challenge(verifier), approval.challenge
            )
        ):
            return _error("invalid_grant")
        return self._issue(viewer, approval.client_id)

    def _poll(self, form):
        if form.get("resource") != self.resource:
            return _error("invalid_target")
        if not form.get("device_code") or not form.get("client_id"):
            return _error("invalid_request")
        key = _digest(form["device_code"])
        device = self.devices.get(key)
        if not device:
            return _error("expired_token")
        if form["client_id"] != device.client_id:
            return _error("invalid_grant")
        if device.pending:
            now = monotonic()
            early = now < device.next_poll
            if early:
                device.interval += 5
            device.next_poll = now + device.interval
            return _error("slow_down" if early else "authorization_pending")
        # No await between the decision check, consumption and issuance.
        self.devices.pop(key, None)
        if not device.viewer or not self._same_role(device.viewer):
            return _error("access_denied")
        return self._issue(device.viewer, device.client_id)

    def _issue(self, viewer: Viewer, client_id):
        # A single reader must not be able to churn the shared token cache.
        # TTLCache iterates in expiry order; grants all have the same lifetime.
        existing = [
            key for key, (user, _) in self.tokens.items() if user.name == viewer.name
        ]
        if len(existing) >= MAX_GRANTS_PER_USER:
            self.tokens.pop(existing[0], None)
        token = AGENT_PREFIX + secrets.token_urlsafe(32)
        self.tokens[_digest(token)] = (viewer, client_id)
        return JSONResponse(
            {
                "access_token": token,
                "token_type": "Bearer",
                "expires_in": LIFETIME,
                "scope": "gist",
            },
            headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
        )

    async def bearer(self, authorization: str | None) -> Viewer | None:
        if authorization:
            scheme, _, token = authorization.partition(" ")
            if scheme.lower() == "bearer" and token.startswith(AGENT_PREFIX):
                key = _digest(token)
                grant = self.tokens.get(key)
                if not grant:
                    raise HTTPException(401, "Expired or revoked hf-gist credential.")
                viewer, _ = grant
                if not self._same_role(viewer):
                    self.tokens.pop(key, None)
                    raise HTTPException(
                        401, "Permissions changed. Reconnect your agent."
                    )
                # Organization access retains the original HF sign-in deadline.
                return viewer
        return await self.auth.bearer(authorization)

    async def revoke(self, request: Request):
        form = await _body(request)
        key = _digest(form.get("token", ""))
        grant = self.tokens.get(key)
        if grant and form.get("client_id") == grant[1]:
            del self.tokens[key]
        return {}

    async def disconnect(self, request: Request):
        self.auth.check_origin(request)
        viewer = self.auth.session_viewer(request)
        if not viewer:
            raise HTTPException(401, "Sign in to disconnect agents.")
        for cache in (self.codes, self.tokens):
            for key, (user, _) in list(cache.items()):
                if user.name == viewer.name:
                    cache.pop(key, None)
        for key, device in list(self.devices.items()):
            if device.viewer and device.viewer.name == viewer.name:
                self.devices.pop(key, None)
        return {"ok": True}
