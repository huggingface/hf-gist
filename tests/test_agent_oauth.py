"""Browser-to-native MCP OAuth. Mock upstream HF and client metadata endpoints."""

import asyncio
import re
import secrets
import shutil
import time
from unittest.mock import AsyncMock, Mock
from urllib.parse import parse_qs, urlencode, urlsplit

import httpx
import httpx2
import pytest
from authlib.oauth2.rfc7636 import create_s256_code_challenge
from fastapi import FastAPI
from fastapi.testclient import TestClient
from playwright.sync_api import sync_playwright

from gist.access import MEMBERSHIP_TTL
from gist.agent_oauth import AgentOAuth
from gist.web import create_app

BASE = "https://team-gist.hf.space"
CALLBACK = "http://127.0.0.1:3030/callback"
ORIGIN = {"Origin": BASE}
LIST = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "tools/call",
    "params": {"name": "hf_gist_list", "arguments": {}},
}
PING = {"jsonrpc": "2.0", "id": 1, "method": "ping"}


@pytest.fixture
def clock(monkeypatch):
    now = Mock(return_value=1000)
    monkeypatch.setattr("gist.agent_oauth.monotonic", now)
    return now


@pytest.fixture
def client(tmp_path, monkeypatch, clock):
    monkeypatch.setenv("GIST_ALLOWLIST", "alice")
    monkeypatch.setenv("OAUTH_CLIENT_ID", "demo")
    app = create_app(tmp_path, BASE)
    hf = app.state.auth.hf
    hf.server_metadata.update(
        authorization_endpoint="https://huggingface.co/oauth/authorize", _loaded_at=1
    )
    hf.fetch_access_token = AsyncMock(
        return_value={"access_token": "hf_secret", "userinfo": {"sub": "123"}}
    )
    hf.userinfo = AsyncMock(return_value={"preferred_username": "alice", "sub": "123"})
    with TestClient(app, base_url=BASE, follow_redirects=False) as c:
        yield c


def register(c, base=BASE, callback=CALLBACK):
    result = c.post(
        "/register",
        json={
            "client_name": "fast-agent",
            "redirect_uris": [callback],
            "token_endpoint_auth_method": "none",
            "grant_types": ["authorization_code", "refresh_token"],
        },
    )
    assert result.status_code == 201
    return authorization(result.json()["client_id"], base, callback)


def authorization(client_id, base=BASE, callback=CALLBACK):
    verifier = secrets.token_urlsafe(64)
    return {
        "response_type": "code",
        "client_id": client_id,
        "redirect_uri": callback,
        "resource": base + "/mcp",
        "scope": "gist",
        "state": "return me&x=1",
        "code_challenge_method": "S256",
        "code_challenge": create_s256_code_challenge(verifier),
    }, verifier


def approval(c, params):
    start = c.get("/authorize", params=params)
    assert start.status_code == 303
    page = signed_in(c, start.headers["location"])
    assert "fast-agent" in page.text and params["redirect_uri"] in page.text
    if params["client_id"].startswith("https://"):
        assert "Metadata host" in page.text and "fast-agent.ai" in page.text
    else:
        assert "Metadata host" not in page.text
    return re.search('name="nonce" value="([^"]+)"', page.text)[1]


def signed_in(c, url):
    page = c.get(url)
    if page.is_redirect:
        login = c.get(page.headers["location"])
        url = urlsplit(login.headers["location"])
        assert url.hostname == "huggingface.co"
        query = parse_qs(url.query)
        assert query["code_challenge_method"] == ["S256"]
        callback = c.get(
            "/login/callback", params={"state": query["state"][0], "code": "upstream"}
        )
        assert callback.status_code == 303
        page = c.get(callback.headers["location"])
    assert page.status_code == 200
    assert "frame-ancestors 'none'" in page.headers["content-security-policy"]
    assert "hf_secret" not in page.text
    return page


def issue(c, client_id=None):
    p, verifier = authorization(client_id) if client_id else register(c)
    nonce = approval(c, p)
    result = c.post(
        "/oauth/consent", headers=ORIGIN, data={"nonce": nonce, "decision": "allow"}
    )
    assert result.status_code == 303
    target, query = result.headers["location"].split("?", 1)
    assert target == CALLBACK
    response = parse_qs(query)
    assert response["state"] == [p["state"]]
    assert response["iss"] == [BASE]
    assert "hf_secret" not in query and "access_token" not in query
    return exchange(p, verifier, response["code"][0])


def exchange(p, verifier, code):
    return {
        "grant_type": "authorization_code",
        "code": code,
        "code_verifier": verifier,
        **{key: p[key] for key in ("client_id", "redirect_uri", "resource")},
    }


def test_anonymous_until_protected_request_or_auth_required(client):
    for message in [
        PING,
        {**PING, "method": "server/discover"},
        {**PING, "method": "initialize"},
        {**PING, "method": "tools/list"},
    ]:
        assert client.post("/mcp", json=message).status_code == 200
        assert client.post("/mcp?auth=required", json=message).status_code == 401
    challenge = client.post(
        "/mcp", json=LIST, headers={"X-HF-Authorization": "Bearer proxy"}
    )
    assert challenge.status_code == 401
    url = re.search(
        'resource_metadata="([^"]+)"', challenge.headers["www-authenticate"]
    )[1]
    meta = client.get(url).json()
    assert meta["resource"] == BASE + "/mcp"
    assert meta["authorization_servers"] == [BASE]
    server = client.get(BASE + "/.well-known/oauth-authorization-server").json()
    assert server["issuer"] == BASE and server["code_challenge_methods_supported"] == [
        "S256"
    ]


def test_authorize_reuse_revoke_and_isolation(client, monkeypatch):
    form = issue(client)
    issued = client.post("/token", data=form)
    assert issued.headers["cache-control"] == "no-store"
    result = issued.json()
    assert result["expires_in"] == 28800 and result["scope"] == "gist"
    assert client.post("/token", data=form).json()["error"] == "invalid_grant"
    token = result["access_token"]
    auth = {"Authorization": "Bearer " + token}
    remote = AsyncMock(side_effect=AssertionError("An agent token was sent to the Hub"))
    monkeypatch.setattr(httpx2.AsyncClient, "get", remote)
    assert client.get("/api/me", headers=auth).status_code == 401
    assert client.post("/mcp", json=LIST).status_code == 401
    assert client.post("/mcp?auth=required", json=PING, headers=auth).status_code == 200
    create = {
        **LIST,
        "params": {
            "name": "hf_gist_create",
            "arguments": {"title": "Demo", "markdown": "OK"},
        },
    }
    saved = client.post("/mcp", json=create, headers=auth).json()["result"][
        "structuredContent"
    ]
    assert saved["owner"] == "alice"
    assert (
        client.post("/mcp", json=LIST, headers=auth).json()["result"][
            "structuredContent"
        ]["items"][0]["id"]
        == saved["id"]
    )
    assert (
        client.post(
            "/revoke", data={"client_id": form["client_id"], "token": token}
        ).status_code
        == 200
    )
    rejected = client.post("/mcp", json=LIST, headers=auth)
    assert rejected.status_code == 401
    assert 'error="invalid_token"' in rejected.headers["www-authenticate"]
    remote.assert_not_awaited()


@pytest.mark.parametrize(
    "key,value",
    [
        ("code_verifier", "x" * 64),
        ("redirect_uri", "http://127.0.0.1:3031/callback"),
        ("client_id", "different"),
        ("resource", "https://other.test/mcp"),
    ],
)
def test_grant_bound_to_request(client, key, value):
    grant = issue(client)
    response = client.post("/token", data={**grant, key: value})
    assert response.status_code == 400 and "access_token" not in response.json()


def test_reject_unregistered_targets_and_missing_pkce(client):
    for redirect in [
        "https://example.org/callback",
        "http://localhost.example.org:3456/",
        "http://localhost:80@other.test/",
        "http://127.0.0.1:99999/",
        "http://localhost:80/a/../b",
    ]:
        assert (
            client.post("/register", json={"redirect_uris": [redirect]}).status_code
            == 400
        )
    p, _ = register(client)
    for change in [
        {"redirect_uri": CALLBACK + "2"},
        {"client_id": p["client_id"] + "x"},
        {"redirect_uri": "http://[::1]:3030/callback"},
    ]:
        assert client.get("/authorize", params=p | change).status_code == 400
    for change in [
        {"code_challenge_method": "plain"},
        {"code_challenge": ""},
        {"resource": BASE + "/api"},
        {"scope": "other"},
    ]:
        response = client.get("/authorize", params=p | change)
        target, query = response.headers["location"].split("?", 1)
        assert target == CALLBACK
        assert "error" in parse_qs(query) and parse_qs(query)["state"] == [p["state"]]
    assert client.get("/authorize?" + urlencode(p) + "&state=x").status_code == 400


def test_native_client_can_choose_a_new_loopback_port(client):
    p, verifier = register(client)
    p["redirect_uri"] = "http://127.0.0.1:49872/callback"
    p.pop("state")
    nonce = approval(client, p)
    res = client.post(
        "/oauth/consent", headers=ORIGIN, data={"decision": "allow", "nonce": nonce}
    )
    target, query = res.headers["location"].split("?", 1)
    assert target == p["redirect_uri"]
    form = exchange(p, verifier, parse_qs(query)["code"][0])
    assert client.post("/token", data=form).status_code == 200


def test_consent_is_explicit_and_bound_to_session(client):
    p, _ = register(client)
    nonce = approval(client, p)
    payload = {"nonce": nonce, "decision": "allow"}
    for origin, data in [
        ("https://other.test", payload),
        (BASE, {**payload, "nonce": "wrong"}),
    ]:
        assert (
            client.post(
                "/oauth/consent", headers={"Origin": origin}, data=data
            ).status_code
            == 403
        )
    saved = client.cookies.get("hf_gist")
    denied = client.post(
        "/oauth/consent", headers=ORIGIN, data={**payload, "decision": "deny"}
    )
    assert parse_qs(urlsplit(denied.headers["location"]).query)["error"] == [
        "access_denied"
    ]
    client.cookies.clear()
    assert (
        client.post("/oauth/consent", headers=ORIGIN, data=payload).status_code == 403
    )
    client.cookies.set("hf_gist", saved)
    assert (
        client.post("/oauth/consent", headers=ORIGIN, data=payload).status_code == 400
    )


def test_mobile_approval_and_disconnect(site):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Requires Chrome or Chromium")
    with httpx.Client(base_url=site) as c, sync_playwright() as pw:
        p, verifier = register(c, site, site + "/")
        browser = pw.chromium.launch(executable_path=chrome)
        page = browser.new_page(viewport={"width": 360, "height": 780})
        page.set_default_timeout(5000)
        page.goto(site + "/login/callback?code=test")
        page.goto(site + "/authorize?" + urlencode(p))
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.click('button[value="allow"]')
        page.wait_for_url(site + "/?*")
        code = parse_qs(urlsplit(page.url).query)["code"][0]
        token = c.post("/token", data=exchange(p, verifier, code)).json()[
            "access_token"
        ]
        auth = {"Authorization": "Bearer " + token}
        assert c.post("/mcp", json=LIST, headers=auth).status_code == 200
        page.goto(site)
        page.click("details.account summary")
        page.click("button[data-modal=disconnect]")
        page.click("#confirm-disconnect")
        page.locator("#disconnect").wait_for(state="hidden")
        assert c.post("/mcp", json=LIST, headers=auth).status_code == 401
        browser.close()


DEVICE_GRANT = "urn:ietf:params:oauth:grant-type:device_code"
DEVICE_CLIENT = {
    "client_name": "fast-agent",
    "grant_types": [DEVICE_GRANT],
    "token_endpoint_auth_method": "none",
}


def start_device(c, base=BASE):
    meta = c.get("/.well-known/oauth-authorization-server").json()
    assert DEVICE_GRANT in meta["grant_types_supported"]
    registration = c.post(meta["registration_endpoint"], json=DEVICE_CLIENT)
    assert registration.status_code == 201
    client = registration.json()
    assert client["grant_types"] == [DEVICE_GRANT] and not client.get("redirect_uris")
    return request_device(c, client["client_id"], base)


def request_device(c, client_id, base=BASE):
    params = {"client_id": client_id, "resource": base + "/mcp"}
    issued = c.post(base + "/device_authorization", data=params | {"scope": "gist"})
    assert issued.headers["cache-control"] == "no-store"
    device = issued.json()
    assert device["interval"] == 2 and device["expires_in"] == 300
    for key in ("verification_uri_complete", "verification_uri"):
        assert device[key].startswith(base + "/")
        assert device["device_code"] not in device[key]
        assert device["user_code"] not in device[key]
    return device, params | {
        "grant_type": DEVICE_GRANT,
        "device_code": device["device_code"],
    }


def device_decision(c, device, decision="allow", host=None):
    url = device["verification_uri_complete"]
    page = signed_in(c, url)
    assert "fast-agent" in page.text and device["user_code"] in page.text
    assert "Local callback" not in page.text and device["device_code"] not in page.text
    if host:
        assert "Metadata host" in page.text and host in page.text
    else:
        assert "Metadata host" not in page.text
    nonce = re.search('name="nonce" value="([^"]+)"', page.text)[1]
    form = {"nonce": nonce, "decision": decision}
    assert c.post("/oauth/consent", data=form).status_code == 403
    result = c.post("/oauth/consent", headers=ORIGIN, data=form)
    assert result.status_code == 200 and device["device_code"] not in result.text
    assert c.get(url).status_code == 400
    assert c.post("/oauth/consent", headers=ORIGIN, data=form).status_code == 403
    return page


def test_device_poll_consent_and_disconnect(client, clock):
    device, poll = start_device(client)
    assert client.post("/token", data=poll).json()["error"] == "authorization_pending"
    assert client.post("/token", data=poll).json()["error"] == "slow_down"
    clock.return_value += 2
    assert client.post("/token", data=poll).json()["error"] == "slow_down"
    clock.return_value += 12
    assert client.post("/token", data=poll).json()["error"] == "authorization_pending"
    device_decision(client, device)
    clock.return_value += 12
    for change in ({"client_id": "wrong"}, {"resource": BASE + "/mcp/"}):
        assert client.post("/token", data=poll | change).status_code == 400
    result = client.post("/token", data=poll).json()
    assert result["scope"] == "gist" and result["expires_in"] == 28800
    auth = {"Authorization": "Bearer " + result["access_token"]}
    assert client.post("/token", data=poll).status_code == 400
    assert client.post("/mcp", headers=auth, json=LIST).status_code == 200
    assert client.get("/api/me", headers=auth).status_code == 401

    device, unclaimed = start_device(client)
    device_decision(client, device)
    headers = ORIGIN | {"X-HF-Gist": "1"}
    assert client.post("/oauth/disconnect", headers=headers).status_code == 200
    assert client.post("/token", data=unclaimed).status_code == 400
    assert client.post("/mcp", headers=auth, json=LIST).status_code == 401


@pytest.mark.parametrize("flow", ["device", "pkce"])
def test_reader_grants_keep_original_membership_deadline(client, monkeypatch, flow):
    now = Mock(return_value=time.time())
    monkeypatch.setattr(time, "time", now)
    headers = ORIGIN | {"X-HF-Gist": "1"}
    signed_in(client, "/oauth/device")

    def create(**policy):
        doc = client.post(
            "/api/gists",
            headers=headers,
            json={"title": "Example", "markdown": "Shared", **policy},
        ).json()
        return {
            **LIST,
            "params": {"name": "hf_gist_get", "arguments": {"id": doc["id"]}},
        }

    team = create(visibility="organization", organizations=["Team"])
    authenticated = create(visibility="authenticated")
    assert client.post("/logout", headers=headers).status_code == 200
    hf = client.app.state.auth.hf
    hf.userinfo.return_value.update(preferred_username="reader", groups=["team"])
    assert "<strong>reader</strong>" in signed_in(client, "/oauth/device").text

    # Even a late approval cannot extend the HF membership snapshot.
    now.return_value += MEMBERSHIP_TTL - 10
    if flow == "device":
        device, grant = start_device(client)
        page = device_decision(client, device)
        assert "read-only access" in page.text and "Delete your gists" not in page.text
    else:
        grant = issue(client)
    token = client.post("/token", data=grant).json()["access_token"]
    auth = {"Authorization": "Bearer " + token}

    def read(message):
        return client.post("/mcp", headers=auth, json=message)

    assert read(team).json()["result"]["structuredContent"]["markdown"] == "Shared"
    assert "403" in read(LIST).json()["result"]["content"][0]["text"]
    now.return_value += 10
    assert read(team).status_code == 401
    assert (
        read(authenticated).json()["result"]["structuredContent"]["markdown"]
        == "Shared"
    )

    # Fresh browser authorization cannot refresh an existing token in place.
    hf.userinfo.return_value.update(groups=[])
    grant = issue(client)
    assert hf.userinfo.await_count == 3
    assert read(team).status_code == 401
    assert client.post("/oauth/disconnect", headers=headers).status_code == 200
    assert client.post("/token", data=grant).json()["error"] == "invalid_grant"
    assert read(authenticated).status_code == 401


def test_missing_membership_snapshot_requires_new_consent(client):
    device, poll = start_device(client)
    url = device["verification_uri_complete"]
    page = signed_in(client, url)
    assert "Delete your gists" in page.text
    nonce = re.search('name="nonce" value="([^"]+)"', page.text)[1]
    client.app.state.auth.memberships.clear()
    response = client.post(
        "/oauth/consent", headers=ORIGIN, data={"nonce": nonce, "decision": "allow"}
    )
    assert response.status_code == 303
    assert response.headers["location"] == "/login?target=" + urlsplit(url).path
    assert client.post("/token", data=poll).json()["error"] == "authorization_pending"
    device_decision(client, device)
    assert "access_token" in client.post("/token", data=poll).json()


def test_reader_approval_never_upgrades_to_publisher(client):
    auth = client.app.state.auth
    auth.hf.userinfo.return_value.update(preferred_username="reader")
    p, _ = register(client)
    nonce = approval(client, p)
    auth.allowed.add("reader")
    response = client.post(
        "/oauth/consent", headers=ORIGIN, data={"nonce": nonce, "decision": "allow"}
    )
    assert response.status_code == 403

    auth.allowed.remove("reader")
    token = client.post("/token", data=issue(client)).json()["access_token"]
    grant = issue(client)
    auth.allowed.add("reader")
    assert client.post("/token", data=grant).json()["error"] == "invalid_grant"
    response = client.post(
        "/mcp", json=LIST, headers={"Authorization": "Bearer " + token}
    )
    assert response.status_code == 401
    assert 'error="invalid_token"' in response.headers["www-authenticate"]


def test_device_client_is_separate_and_resource_bound(client):
    for invalid in (
        {"redirect_uris": [CALLBACK]},
        {
            "grant_types": [DEVICE_GRANT, "authorization_code"],
            "redirect_uris": [CALLBACK],
        },
        {"token_endpoint_auth_method": "client_secret_basic"},
    ):
        assert client.post("/register", json=DEVICE_CLIENT | invalid).status_code == 400
    native, _ = register(client)
    _, poll = start_device(client)
    assert (
        client.get(
            "/authorize", params=native | {"client_id": poll["client_id"]}
        ).status_code
        == 400
    )
    for change in (
        {"client_id": native["client_id"]},
        {"client_id": "unsigned"},
        {"resource": "https://other.test/mcp"},
        {"scope": "other"},
    ):
        form = {"client_id": poll["client_id"], "resource": poll["resource"]}
        assert (
            client.post("/device_authorization", data=form | change).status_code == 400
        )


def test_device_denied_expired_or_removed_from_allowlist(client, clock):
    device, poll = start_device(client)
    device_decision(client, device, "deny")
    assert client.post("/token", data=poll).json()["error"] == "access_denied"
    device, poll = start_device(client)
    clock.return_value += 300
    assert client.get(device["verification_uri_complete"]).status_code == 400
    assert client.post("/token", data=poll).json()["error"] == "expired_token"
    device, poll = start_device(client)
    device_decision(client, device)
    client.app.state.auth.allowed.clear()
    assert client.post("/token", data=poll).json()["error"] == "access_denied"


def test_device_code_entry_limits_attempts(client):
    device, _ = start_device(client)
    url = device["verification_uri"]
    assert 'name="user_code"' in signed_in(client, url).text
    assert client.post(url, data={"user_code": device["user_code"]}).status_code == 403
    for _ in range(10):
        assert (
            client.post(url, headers=ORIGIN, data={"user_code": "wrong"}).status_code
            == 400
        )
    assert (
        client.post(
            url, headers=ORIGIN, data={"user_code": device["user_code"]}
        ).status_code
        == 429
    )


def test_mobile_device_code_entry(site):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Requires Chrome or Chromium")
    with httpx.Client(base_url=site) as c, sync_playwright() as pw:
        device, poll = start_device(c, site)
        browser = pw.chromium.launch(executable_path=chrome)
        page = browser.new_page(viewport={"width": 360, "height": 780})
        page.set_default_timeout(5000)
        page.goto(site + "/login/callback?code=test")
        page.goto(device["verification_uri"])
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        field = page.get_by_label("Enter the code shown in your terminal")
        code = device["user_code"]
        assert "with or without the hyphen" in page.inner_text("main")
        field.press_sequentially(code[:4].lower())
        assert field.input_value() == code[:5]
        field.press("Backspace")
        assert field.input_value() == code[:4]
        field.press_sequentially(code[4:].lower())
        assert field.input_value() == code
        field.clear()
        field.press_sequentially(code.lower().replace("-", ""))
        assert field.input_value() == code
        field.fill(code.lower().replace("-", ""))
        assert field.input_value() == code
        field.fill(code)
        assert field.input_value() == code
        page.click("main button[type=submit]")
        assert page.inner_text("#user-code") == device["user_code"]
        assert "matches your terminal" in page.inner_text("main .warning")
        assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
        page.click('button[value="allow"]')
        assert page.inner_text("main h1") == "Agent connected"
        assert "access_token" in c.post("/token", data=poll).json()
        browser.close()


CLIENT_URL = "https://fast-agent.ai/oauth/client-v3.json"
METADATA = {
    "client_id": CLIENT_URL,
    "client_name": "fast-agent",
    "application_type": "native",
    "grant_types": ["authorization_code", "refresh_token", DEVICE_GRANT],
    "response_types": ["code"],
    "redirect_uris": ["http://127.0.0.1/callback"],
    "token_endpoint_auth_method": "none",
}


@pytest.fixture
def fetch(monkeypatch):
    fetch = AsyncMock(return_value=(METADATA, 300))
    monkeypatch.setattr("gist.cimd.fetch_metadata", fetch)
    return fetch


def test_cimd_both_grants_consent_and_cache(client, fetch):
    meta = client.get("/.well-known/oauth-authorization-server").json()
    assert meta["client_id_metadata_document_supported"] is True
    assert meta["registration_endpoint"] == BASE + "/register"
    assert meta["device_authorization_endpoint"] == BASE + "/device_authorization"

    form = issue(client, CLIENT_URL)
    assert client.post("/token", data=form).status_code == 200
    device, poll = request_device(client, CLIENT_URL)
    device_decision(client, device, host="fast-agent.ai")
    wrong = poll | {"client_id": CLIENT_URL.upper()}
    assert client.post("/token", data=wrong).json()["error"] == "invalid_grant"
    assert client.post("/token", data=poll).status_code == 200
    fetch.assert_awaited_once_with(CLIENT_URL)


def test_cimd_pkce_and_exact_exchange_binding(client, fetch):
    params, _ = authorization(CLIENT_URL)
    for redirect in ("http://localhost:3030/callback", CALLBACK + "/other"):
        r = client.get("/authorize", params=params | {"redirect_uri": redirect})
        assert r.status_code == 400 and "location" not in r.headers
    r = client.get("/authorize", params=params | {"code_challenge_method": "plain"})
    assert "error=invalid_request" in r.headers["location"]
    for change in (
        {"client_id": CLIENT_URL + "2"},
        {"redirect_uri": "http://127.0.0.1:4532/callback"},
        {"code_verifier": "x" * 64},
    ):
        exchange = issue(client, CLIENT_URL) | change
        assert client.post("/token", data=exchange).json()["error"] == "invalid_grant"
    form = issue(client, CLIENT_URL)
    for extra in ({"client_secret": ""}, {"client_assertion": "x"}):
        assert (
            client.post("/token", data=form | extra).json()["error"] == "invalid_client"
        )
    r = client.post("/token", data=form, headers={"Authorization": "Basic abc"})
    assert r.json()["error"] == "invalid_client"
    r = client.post("/device_authorization", data=params | {"client_secret": "x"})
    assert r.json()["error"] == "invalid_client"
    fetch.assert_awaited_once_with(CLIENT_URL)


def test_cimd_reject_invalid_metadata_before_redirect_or_device_issue(client, fetch):
    params, _ = authorization(CLIENT_URL)
    for change in (
        {"client_id": "https://FAST-AGENT.ai/oauth/client-v3.json"},
        {"client_name": "fake\nname"},
        {"application_type": "web"},
        {"client_secret": None},
        {"client_secret_expires_at": 0},
        {"jwks": {}},
        {"token_endpoint_auth_method": "client_secret_post"},
        {"token_endpoint_auth_methods_supported": ["client_secret_basic", "none"]},
        {"token_endpoint_auth_methods_supported": []},
        {"scope": "other"},
        {"response_types": ["token"]},
        {"grant_types": [DEVICE_GRANT], "response_types": []},
        {"response_types": "code"},
        {"grant_types": ["refresh_token"]},
        {"grant_types": [[], DEVICE_GRANT]},
        {"grant_types": DEVICE_GRANT},
        {"redirect_uris": []},
        {"redirect_uris": [CALLBACK, "https://example.org/callback"]},
    ):
        fetch.return_value = METADATA | change, 300
        for r in (
            client.get("/authorize", params=params),
            client.post("/device_authorization", data=params),
        ):
            assert r.status_code == 400 and r.json()["error"] == "invalid_client"
            assert "location" not in r.headers
    fetch.side_effect = [
        TimeoutError(),
        httpx.ConnectError("TLS failure"),
        (METADATA, 300),
    ]
    for _ in range(2):
        r = client.get("/authorize", params=params)
        assert r.status_code == 400 and "location" not in r.headers
    assert client.get("/authorize", params=params).status_code == 303


def test_cimd_grants_do_not_imply_each_other(client, fetch):
    params, _ = authorization(CLIENT_URL)
    fetch.return_value = (
        {
            "client_id": CLIENT_URL,
            "redirect_uris": [CALLBACK],
        },
        0,
    )
    assert client.get("/authorize", params=params).status_code == 303
    r = client.post("/device_authorization", data=params)
    assert r.json()["error"] == "unauthorized_client"
    fetch.return_value = METADATA | {"grant_types": [DEVICE_GRANT]}, 0
    r = client.get("/authorize", params=params)
    assert r.json()["error"] == "unauthorized_client" and "location" not in r.headers
    fetch.return_value = DEVICE_CLIENT | {"client_id": CLIENT_URL}, 0
    request_device(client, CLIENT_URL)
    assert fetch.await_count == 4


async def test_cimd_saturation_fails_closed(fetch):
    server = AgentOAuth(FastAPI(), Mock(base_url=BASE, secret="test"), None)
    release = asyncio.Event()

    async def busy(client_id):
        await release.wait()
        return METADATA, 300

    fetch.side_effect = busy
    tasks = [asyncio.create_task(server._client(CLIENT_URL)) for _ in range(4)]
    await asyncio.sleep(0)
    try:
        assert await asyncio.wait_for(server._client(CLIENT_URL), 1) is None
        assert fetch.await_count == 4
    finally:
        release.set()
        await asyncio.gather(*tasks)


def test_publisher_grant_revoked_on_role_change(client):
    token = client.post("/token", data=issue(client)).json()["access_token"]
    headers = {"Authorization": "Bearer " + token}
    client.app.state.auth.allowed.clear()
    assert client.post("/mcp", json=LIST, headers=headers).status_code == 401
    client.app.state.auth.allowed.add("alice")
    assert client.post("/mcp", json=LIST, headers=headers).status_code == 401


def test_grant_limit_is_per_user(client, monkeypatch):
    monkeypatch.setattr("gist.agent_oauth.MAX_GRANTS_PER_USER", 1)

    def connect():
        token = client.post("/token", data=issue(client)).json()["access_token"]
        return {"Authorization": "Bearer " + token}

    publisher = connect()
    client.post("/logout", headers=ORIGIN | {"X-HF-Gist": "1"})
    client.app.state.auth.hf.userinfo.return_value.update(preferred_username="reader")
    first, second = connect(), connect()
    assert (
        client.post("/mcp?auth=required", json=PING, headers=first).status_code == 401
    )
    for headers in (publisher, second):
        assert (
            client.post("/mcp?auth=required", json=PING, headers=headers).status_code
            == 200
        )
