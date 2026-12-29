"""End-to-end through ASGI. Mock only the remote OAuth exchange."""

from unittest.mock import AsyncMock
from urllib.parse import parse_qs, urlsplit

import httpx2
import pytest
from fastapi.testclient import TestClient

from gist.web import create_app

URL = "https://testserver"
WRITE = {"X-HF-Gist": "1", "Origin": URL}


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.setenv("GIST_ALLOWLIST", "alice, bob")
    monkeypatch.setenv("OAUTH_CLIENT_ID", "test")
    return create_app(tmp_path, URL)


def sign_in(client, username="alice", **claims):
    hf = client.app.state.auth.hf
    hf.authorize_access_token = AsyncMock(return_value={"access_token": "opaque"})
    hf.userinfo = AsyncMock(return_value={"preferred_username": username, **claims})
    return client.get("/login/callback?code=sample", follow_redirects=False)


def test_login(app):
    auth = app.state.auth
    auth.hf.server_metadata.update(
        authorization_endpoint="https://huggingface.co/oauth/authorize", _loaded_at=1
    )
    with TestClient(app, base_url=URL) as client:
        login = client.get("/login", follow_redirects=False)
        params = parse_qs(urlsplit(login.headers["location"]).query)
        assert params["redirect_uri"] == [URL + "/login/callback"]
        assert params["code_challenge_method"] == ["S256"]
        assert params["scope"] == ["openid profile read-memberships"]
        assert client.get("/login/callback?code=bad&state=invalid").status_code == 401
        assert sign_in(client, "mallory").status_code == 303
        assert client.get("/api/me").json() == {"owner": None, "viewer": "mallory"}
        assert client.get("/new").status_code == 403
        assert sign_in(client).status_code == 303
        assert client.get("/api/me").json() == {"owner": "alice"}
        assert (
            client.post(
                "/logout", headers={"Origin": "https://example.org", "X-HF-Gist": "1"}
            ).status_code
            == 403
        )
        assert client.post("/logout").status_code == 403
        assert client.post("/logout", headers=WRITE).status_code == 200
        assert client.get("/api/me").json() == {"owner": None}


@pytest.mark.parametrize(
    ("hosts", "space"),
    [
        ("team-gist.hf.space, notes.example", "https://team-gist.hf.space"),
        (" notes.example, , team-gist.hf.space ", "https://team-gist.hf.space"),
        (", gist.example, notes.example", "https://gist.example"),
    ],
)
def test_space_login_and_public_links(tmp_path, monkeypatch, hosts, space):
    monkeypatch.setenv("SPACE_ID", "team/gist")
    monkeypatch.setenv("SPACE_HOST", hosts)
    monkeypatch.setenv("SPACE_SIGNING_SECRET", "test")
    monkeypatch.setenv("GIST_ALLOWLIST", "alice")
    monkeypatch.setenv("OAUTH_CLIENT_ID", "test")
    app = create_app(tmp_path)
    hf = app.state.auth.hf
    hf.server_metadata.update(
        authorization_endpoint="https://huggingface.co/oauth/authorize", _loaded_at=1
    )
    hf.fetch_access_token = AsyncMock(return_value={"access_token": "opaque"})
    hf.userinfo = AsyncMock(return_value={"preferred_username": "alice"})

    with TestClient(app, base_url=space, follow_redirects=False) as c:
        invalid = c.get("https://other.test/login?target=//other.test")
        assert invalid.headers["location"] == space + "/login/start"
        alias = c.get("https://notes.example/login?target=/new")
        assert alias.headers["location"] == space + "/login/start?target=/new"
        assert "set-cookie" not in alias.headers
        proxied = c.get("/login/start", headers={"Host": "space.internal"})
        assert proxied.headers["location"].startswith(
            "https://huggingface.co/oauth/authorize?"
        )
        login = c.get(
            alias.headers["location"], headers={"X-Forwarded-Host": "other.test"}
        )
        params = parse_qs(urlsplit(login.headers["location"]).query)
        assert params["redirect_uri"] == [space + "/login/callback"]
        callback = c.get(
            "/login/callback", params={"code": "sample", "state": params["state"][0]}
        )
        assert callback.headers["location"] == "/new"
        assert c.get("https://notes.example/api/me").json() == {"owner": None}

        doc = c.post(
            "/api/gists",
            headers={"X-HF-Gist": "1", "Origin": space},
            json={"title": "Example", "markdown": "Notes", "slug": "example"},
        ).json()
        assert doc["url"] == space + "/@alice/example"
        page = c.get("https://notes.example/@alice/example").text
        assert f'<link rel="canonical" href="{space}/@alice/example">' in page
        assert f'data-copy="{space}/@alice/example"' in page
        assert (
            c.post(
                "/logout", headers={"X-HF-Gist": "1", "Origin": "https://notes.example"}
            ).status_code
            == 403
        )


def test_publish_through_browser_read_through_mcp(app, tmp_path):
    with TestClient(app, base_url=URL) as client:
        assert client.get("/").status_code == 200
        assert client.get("/api/gists").status_code == 401
        sign_in(client)
        assert client.get("/new").status_code == 200
        data = {
            "title": "<title>",
            "markdown": "## Trial\n\n[CSV](test.csv)\n<script>hi()</script>",
            "attachments": [{"name": "test.csv", "data": "YQo="}],
        }
        assert client.post("/api/gists", json=data).status_code == 403
        res = client.post("/api/gists", json=data, headers=WRITE)
        assert res.status_code == 201, res.text
        doc = res.json()
        api = "/api/gists/" + doc["id"]
        url = doc["url"]
        assert client.get(url + "/edit").status_code == 200
        assert doc["id"] in client.get("/").text
        update = {"ifRevision": 1, "title": "A second draft"}
        assert client.patch(api, json=update, headers=WRITE).json()["revision"] == 2
        assert client.patch(api, json=update, headers=WRITE).status_code == 409
        assert client.get(url).status_code == 200
        assert client.post("/logout", headers=WRITE).is_success
        assert client.get(api + "/stats").status_code == 401
        assert client.get(url + "/edit", follow_redirects=False).status_code == 307
        assert client.get(doc["attachments"][0]["url"]).content == b"a\n"
        source = client.get(url + ".md")
        assert source.content == data["markdown"].encode()
        assert source.headers["x-content-type-options"] == "nosniff"
        assert "no-store" in source.headers["cache-control"]
        anon = client.get(url)
        assert anon.status_code == 200 and "A second draft" in anon.text
        assert "<script>hi()" not in anon.text
        assert "noindex" in anon.headers["x-robots-tag"]
        assert doc["id"] + "/r/2/card.png" in anon.text
        assert client.get(url + "/r/2/card.png").headers["content-type"] == "image/png"
        assert (
            "&lt;title&gt;"
            in client.get(url + "/r/1", headers={"user-agent": "Slackbot"}).text
        )

        def mcp(name):
            return client.post(
                "/mcp",
                json={
                    "jsonrpc": "2.0",
                    "id": 1,
                    "method": "tools/call",
                    "params": {
                        "name": "hf_gist_" + name,
                        "arguments": {"id": doc["uri"]},
                    },
                },
            )

        assert (
            mcp("get").json()["result"]["structuredContent"]["markdown"]
            == data["markdown"]
        )
        sign_in(client, "bob")
        assert client.get(api + "/stats").status_code == 403
        assert client.get(url + "/edit").status_code == 403
        assert client.get("/api/gists").json() == {"items": []}
        assert (
            client.patch(
                api, json={"ifRevision": 2, "title": "x"}, headers=WRITE
            ).status_code
            == 403
        )
        sign_in(client)
        assert mcp("stats").status_code == 401  # no cookie auth via MCP
        assert client.get(api + "/stats").json() == {"views": 1, "today": 1}
    with TestClient(create_app(tmp_path, URL), base_url=URL) as client:
        sign_in(client)
        assert client.get(api + "/stats").json()["views"] == 1
        assert client.get(api).json()["revision"] == 2
        assert client.request(
            "DELETE", api, json={"ifRevision": 2}, headers=WRITE
        ).is_success
        for path in [
            url,
            url + "/r/1",
            url + ".md",
            url + "/r/1.md",
            doc["attachments"][0]["url"],
            url + "/r/2/card.png",
        ]:
            assert client.get(path).status_code == 404


def test_static_assets(app):
    import re

    with TestClient(app, base_url=URL) as client:
        sign_in(client)
        for url in ("/", "/new"):
            page = client.get(url)
            assert page.headers["cache-control"] == "private, no-store"
            assets = re.findall(r'(?:src|href)="(/static/[^"]+)"', page.text)
            assert assets
            for asset in assets:
                response = client.get(asset)
                assert response.is_success, asset
                assert "immutable" in response.headers["cache-control"]
                assert "set-cookie" not in response.headers
        assert "immutable" not in client.get("/static/app.js").headers["cache-control"]
        missing = client.get(assets[0] + ".missing")
        assert missing.status_code == 404
        assert missing.headers["cache-control"] == "private, no-store"


async def test_hub_metadata(monkeypatch):
    import httpx
    from fastapi import HTTPException

    from gist.hub import Hub

    fetched = []

    async def load(client, url, **kwargs):
        fetched.append(url)
        assert "authorization" not in client.headers
        return httpx.Response(
            200,
            request=httpx.Request("GET", url),
            json={
                "private": url.endswith("private"),
                "description": "Run artifacts",
                "totalFiles": 4,
                "size": 12300,
            },
        )

    monkeypatch.setattr(httpx.AsyncClient, "get", load)
    hub = Hub()
    data = await hub.load("bucket", "owner/results")
    assert data["fields"]["Files"] == "4" and data["description"] == "Run artifacts"
    assert await hub.load("bucket", "owner/results") == data
    assert fetched == ["https://huggingface.co/api/buckets/owner/results"]
    with pytest.raises(HTTPException) as err:
        await hub.load("bucket", "owner/private")
    assert err.value.status_code == 404
    with pytest.raises(HTTPException) as err:
        await hub.load("model", "../foo")
    assert err.value.status_code == 400


async def test_hub_negative_cache_and_deduplication(monkeypatch):
    import asyncio

    import httpx
    from fastapi import HTTPException

    from gist.hub import Hub

    calls = []

    async def missing(client, url, **kwargs):
        calls.append(url)
        await asyncio.sleep(0)
        return httpx.Response(404, request=httpx.Request("GET", url))

    monkeypatch.setattr(httpx.AsyncClient, "get", missing)
    hub = Hub()

    async def visit():
        with pytest.raises(HTTPException) as err:
            await hub.load("model", "test/unavailable")
        assert err.value.status_code == 404

    await asyncio.gather(*(visit() for _ in range(5)))
    await visit()
    assert len(calls) == 1
    await hub.close()


def test_unlisted_permalink_preserves_history(app):
    with TestClient(app, base_url=URL) as c:
        denied = c.post("/api/gists", json={})
        assert "no-store" in denied.headers["cache-control"]
        sign_in(c)
        first = c.post(
            "/api/gists",
            headers=WRITE,
            json={"title": "Trial", "markdown": "Report v1"},
        ).json()
        pinned = first["url"] + "/r/1"
        page = c.get(pinned).text
        assert f'<link rel="canonical" href="{pinned}">' in page
        assert f'<meta property="og:url" content="{pinned}">' in page
        api = "/api/gists/" + first["id"]
        latest = c.patch(
            api,
            headers=WRITE,
            json={"slug": "my-study", "markdown": "Report v2", "ifRevision": 1},
        ).json()
        assert latest["url"] == URL + "/@alice/my-study"
        c.post("/logout", headers=WRITE)
        for url in (first["url"], latest["url"]):
            for suffix, content in (("/r/1", "Report v1"), ("", "Report v2")):
                page = c.get(url + suffix).text
                canonical = latest["url"] + suffix
                assert content in page
                assert f'type="text/markdown" href="{canonical}.md"' in page
                source_url = url + suffix + ".md"
                source = c.get(source_url)
                assert source.status_code == 200
                assert source.headers["content-type"] == "text/markdown; charset=utf-8"
                assert source.text == content
                head = c.head(source_url)
                assert head.status_code == 200 and not head.content
                assert head.headers["content-type"] == source.headers["content-type"]
                assert f'<link rel="canonical" href="{canonical}">' in page
                assert f'<meta property="og:url" content="{canonical}">' in page
        assert c.get("/@bob/my-study").status_code == 404
        assert c.get("/@bob/my-study.md").status_code == 404
        assert c.get("/@alice/my-study/r/99.md").status_code == 404
        assert c.head(latest["url"]).status_code == 200


def test_restricting_a_gist_protects_all_routes_and_cached_revisions(app):
    with TestClient(app, base_url=URL, follow_redirects=False) as c:
        sign_in(c)
        doc = c.post(
            "/api/gists",
            headers=WRITE,
            json={
                "title": "Restricted title",
                "markdown": "Hidden paragraph",
                "slug": "example",
                "attachments": [{"name": "secret.txt", "data": "aGVsbG8="}],
            },
        ).json()
        path = "/g/" + doc["id"]
        api = "/api/gists/" + doc["id"]
        named = "/@alice/example"
        paths = [path, named, path + "/r/1", named + "/r/1"]
        raw = [x + ".md" for x in paths] + [
            api,
            api + "?revision=1",
            doc["attachments"][0]["url"],
            path + "/r/1/card.png",
        ]
        for url in paths + raw:
            response = c.get(url)
            assert response.status_code == 200
            assert "no-store" in response.headers["cache-control"]

        change = {
            "ifRevision": 1,
            "visibility": "organization",
            "organizations": ["Team-B", "lab"],
            "markdown": "New paragraph",
        }
        assert c.patch(api, headers=WRITE, json=change).status_code == 200
        assert c.get(api + "/stats").status_code == 200
        assert c.get(path + "/edit").status_code == 200
        assert c.get(named + "/r/1.md").text == "Hidden paragraph"
        c.post("/logout", headers=WRITE)

        for url in paths:
            r = c.get(url)
            assert (
                r.status_code == 307 and r.headers["location"] == "/login?target=" + url
            )
            assert c.head(url).status_code == 401
        for url in raw:
            assert c.get(url).status_code == 401
        for url in (raw[0], raw[-2]):
            assert c.get(url, headers={"Accept": "text/html"}).status_code == 307
        assert c.head(raw[-1]).status_code == 401

        # Another publisher has no special access. Never reveal title, OAuth
        # claim requirements, file names, Markdown, or the file body on denial.
        sign_in(c, "bob", groups=["other"])
        for url in paths + raw:
            r = c.get(url)
            assert r.status_code == 403
            assert "no-store" in r.headers["cache-control"]
            for text in (
                "Restricted title",
                "paragraph",
                "team-b",
                "secret.txt",
                "hello",
            ):
                assert text not in r.text

        sign_in(c, "reader", groups=["TEAM-B"])
        for url in paths + raw:
            assert c.get(url).status_code == 200
        assert c.get(raw[-2]).content == b"hello"
        assert c.get(api + "?revision=1").json()["organizations"] == ["team-b", "lab"]
        assert c.get(path + "/edit").status_code == 403
        assert c.get(api + "/stats").status_code == 403
        assert c.get("/api/gists").status_code == 403
        assert (
            c.patch(
                api, headers=WRITE, json={"ifRevision": 2, "visibility": "public"}
            ).status_code
            == 403
        )
        assert c.post("/api/gists", headers=WRITE, json={}).status_code == 403

        app.state.auth.memberships.clear()  # restart / expired org snapshot
        assert c.get(api).status_code == 401
        assert c.get(named).headers["location"] == "/login?target=" + named
        sign_in(c, "reader", groups=[])
        assert c.get(named).status_code == 403


def test_oauth_returns_to_pinned_org_link(app):
    hf = app.state.auth.hf
    hf.server_metadata.update(
        authorization_endpoint="https://huggingface.co/oauth/authorize", _loaded_at=1
    )
    hf.fetch_access_token = AsyncMock(return_value={"access_token": "opaque"})
    hf.userinfo = AsyncMock(return_value={"preferred_username": "alice"})

    with TestClient(app, base_url=URL, follow_redirects=False) as c:

        def login(url):
            redirect = c.get(url)
            params = parse_qs(urlsplit(redirect.headers["location"]).query)
            return c.get(
                "/login/callback",
                params={"code": "sample", "state": params["state"][0]},
            )

        login("/login")
        doc = c.post(
            "/api/gists",
            headers=WRITE,
            json={
                "title": "T",
                "markdown": "Body",
                "slug": "trial",
                "visibility": "organization",
                "organizations": ["example-org"],
            },
        ).json()
        c.post("/logout", headers=WRITE)
        hf.userinfo.return_value = {
            "preferred_username": "reader",
            "orgs": [{"preferred_username": "example-org"}],
        }
        for url in ("/@alice/trial/r/1", "/g/" + doc["id"] + "/r/1"):
            start = c.get(url + "?ignore=true")
            callback = login(start.headers["location"])
            assert callback.headers["location"] == url
            assert c.get(url).status_code == 200
            c.post("/logout", headers=WRITE)


@pytest.mark.parametrize(
    "claims",
    [
        {"orgs": [{"name": "target", "preferred_username": "other"}]},
        {"orgs": [{"name": "target"}]},
        {
            "groups": ["target"],
            "orgs": [{"preferred_username": "target", "securityRestrictions": ["sso"]}],
        },
        {"groups": "target"},
        {"groups": ["target-suffix", None, {"name": "target"}]},
        {},
    ],
)
def test_only_trust_verified_org_handles(app, claims):
    with TestClient(app, base_url=URL) as c:
        sign_in(c)
        doc = c.post(
            "/api/gists",
            headers=WRITE,
            json={
                "title": "T",
                "markdown": "Body",
                "visibility": "organization",
                "organizations": ["target"],
            },
        ).json()
        sign_in(c, "reader", **claims)
        assert c.get(doc["url"]).status_code == 403


def test_bearer_and_signed_in_visibility(app, monkeypatch):
    with TestClient(app, base_url=URL, follow_redirects=False) as c:
        sign_in(c)
        data = {"title": "T", "markdown": "Body", "visibility": "authenticated"}
        doc = c.post("/api/gists", headers=WRITE, json=data).json()
        api = "/api/gists/" + doc["id"]
        assert (
            c.patch(api, headers=WRITE, json={"ifRevision": 1, "title": "New"}).json()[
                "visibility"
            ]
            == "authenticated"
        )
        other = c.post(
            "/api/gists",
            headers=WRITE,
            json={**data, "visibility": "organization", "organizations": ["lab"]},
        ).json()
        c.post("/logout", headers=WRITE)
        assert c.get(api).status_code == 401
        sign_in(c, "reader")
        assert c.get(api).status_code == 200
        assert c.get(other["url"]).status_code == 403
        c.post("/logout", headers=WRITE)

        remote = AsyncMock(
            return_value=httpx2.Response(
                200, json={"type": "user", "name": "reader", "orgs": [{"name": "Lab"}]}
            )
        )
        monkeypatch.setattr(httpx2.AsyncClient, "get", remote)
        headers = {"Authorization": "Bearer opaque"}
        assert c.get(api, headers=headers).status_code == 200
        assert c.get(other["url"] + ".md", headers=headers).text == "Body"
        assert c.post("/api/gists", headers=headers, json=data).status_code == 403
        assert remote.await_count == 1


@pytest.mark.parametrize(
    "policy",
    [
        {"visibility": None},
        {"visibility": "organization"},
        {"visibility": "private"},
        {"organizations": ["team"]},
        {"visibility": "public", "organizations": ["team"]},
        {"visibility": "organization", "organizations": ["team,other"]},
    ],
)
def test_reject_invalid_visibility_instead_of_publishing(app, policy):
    with TestClient(app, base_url=URL) as c:
        sign_in(c)
        r = c.post(
            "/api/gists",
            headers=WRITE,
            json={"title": "T", "markdown": "Body", **policy},
        )
        assert r.status_code == 422
        assert not c.get("/api/gists").json()["items"]


def test_public_resources_do_not_forward_bearer_to_hub(app, monkeypatch):
    remote = AsyncMock(return_value=httpx2.Response(401))
    monkeypatch.setattr(httpx2.AsyncClient, "get", remote)
    with TestClient(app, base_url=URL) as c:
        sign_in(c)
        doc = c.post(
            "/api/gists",
            headers=WRITE,
            json={
                "title": "T",
                "markdown": "M",
                "attachments": [{"name": "sample.txt", "data": "aGk="}],
            },
        ).json()
        api = "/api/gists/" + doc["id"]
        urls = [api, doc["attachments"][0]["url"], doc["url"] + "/r/1/card.png"]
        headers = {"Authorization": "Bearer expired"}
        for url in urls:
            assert c.get(url, headers=headers).status_code == 200
        remote.assert_not_awaited()
        c.patch(
            api, headers=WRITE, json={"ifRevision": 1, "visibility": "authenticated"}
        ).raise_for_status()
        for url in urls:
            # Explicit credentials must not fall back to the author's cookie.
            assert c.get(url, headers=headers).status_code == 401
        assert remote.await_count == len(urls)
