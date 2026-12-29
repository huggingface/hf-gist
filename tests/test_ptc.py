"""MCP contracts through the real ASGI route, with no Hub or Space traffic."""

import base64
import io
import json
import runpy
from hashlib import sha256
from pathlib import Path
from unittest.mock import Mock

import httpx
import pytest
import yaml
from fastapi import HTTPException
from fastapi.testclient import TestClient
from mcp import ClientSession
from mcp.client.streamable_http import streamable_http_client
from PIL import Image

from gist import ptc
from gist.access import Viewer
from gist.auth import Auth
from gist.web import create_app

BASE = "https://testserver"
BEARER = {"Authorization": "Bearer test-alice"}
MODERN = {"MCP-Protocol-Version": "2026-07-28"}


@pytest.fixture
def app(tmp_path, monkeypatch):
    async def bearer(self, value):
        if value == "Bearer invalid":
            raise HTTPException(401, "Invalid token")
        return {
            "Bearer test-alice": Viewer("alice", publisher=True),
            "Bearer test-bob": Viewer("bob", publisher=True),
            "Bearer test-reader": Viewer("reader", frozenset({"team"})),
            "Bearer test-retired": Viewer("alice"),
            "Bearer test-stale": Viewer(
                "stale", frozenset({"team"}), memberships_until=0
            ),
        }.get(value)

    monkeypatch.setattr(Auth, "bearer", bearer)
    return create_app(tmp_path, BASE)


@pytest.fixture
def client(app):
    with TestClient(app, base_url=BASE) as http:
        yield http


def rpc(client, method, params=None, headers=None):
    body = {"jsonrpc": "2.0", "id": "q", "method": method, "params": params or {}}
    resp = client.post("/mcp", json=body, headers=headers)
    assert resp.status_code == 200
    message = resp.json()
    assert message["id"] == "q"
    return message


def call(client, tool, *, user="alice", error=None, **args):
    headers = {"Authorization": f"Bearer test-{user}"} if user else {}
    params = {"name": "hf_gist_" + tool, "arguments": args}
    result = rpc(client, "tools/call", params, headers)["result"]
    if error:
        assert result["isError"] and error in result["content"][0]["text"]
        return
    assert not result["isError"], result["content"]
    value = result["structuredContent"]
    text = result["content"][0]["text"]
    if args.get("as_base64"):
        assert value["data"] not in text
    else:
        assert json.loads(text) == value
    return value


def test_mcp_accepts_only_configured_space_urls(tmp_path, monkeypatch):
    from gist.store import Store

    monkeypatch.setenv("SPACE_ID", "team/gist")
    monkeypatch.setenv("SPACE_HOST", "team-gist.hf.space, notes.example")
    monkeypatch.setenv("SPACE_SIGNING_SECRET", "test")
    monkeypatch.setenv("GIST_ALLOWLIST", "alice")
    space = "https://team-gist.hf.space"
    doc = Store(tmp_path, space).create("alice", "Title", "Notes", slug="sample")
    with TestClient(create_app(tmp_path), base_url=space) as client:
        for origin in (space, "https://notes.example"):
            saved = call(client, "get", user=None, id=origin + "/@alice/sample/r/1")
            assert saved["url"] == doc["url"]
        call(
            client,
            "get",
            user=None,
            id="https://notes.example.org/@alice/sample",
            error="external URL",
        )


async def test_sdk_handshake_and_typed_results(app):
    # The v1 SDK also validates structuredContent against each tool's outputSchema.
    async with (
        httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), headers=BEARER
        ) as http,
        streamable_http_client(BASE + "/mcp", http_client=http) as (
            rx,
            tx,
            _,
        ),
        ClientSession(rx, tx) as session,
    ):
        hello = await session.initialize()
        assert hello.serverInfo.name == "hf-gist"
        tools = {t.name: t for t in (await session.list_tools()).tools}
        assert set(tools) == set(ptc.OPERATIONS)
        assert len(tools) == 8
        assert all(t.outputSchema for t in tools.values())
        assert tools["hf_gist_delete"].annotations.destructiveHint
        assert not tools["hf_gist_update"].annotations.destructiveHint
        assert tools["hf_gist_get"].annotations.readOnlyHint
        assert tools["hf_gist_stats"].title == "Page view analytics"
        create = tools["hf_gist_create"].inputSchema["properties"]
        update = tools["hf_gist_update"].inputSchema["properties"]
        title = create["title"]
        assert "title" not in title and title["maxLength"] == 160
        assert create["visibility"]["default"] == "public"
        assert create["visibility"]["enum"] == [
            "public",
            "authenticated",
            "organization",
        ]
        assert update["visibility"].get("default") is None
        for schema in (create, update):
            assert schema["organizations"]["maxItems"] == 20
        skill = (await session.list_resources()).resources[0]
        assert (
            "hf_gist_create"
            in (await session.read_resource(skill.uri)).contents[0].text
        )
        saved = await session.call_tool(
            "hf_gist_create", {"title": "One", "markdown": "Hello"}
        )
        got = await session.call_tool(
            "hf_gist_get", {"id": saved.structuredContent["uri"]}
        )
        assert got.structuredContent["markdown"] == "Hello"
        meta = await session.call_tool(
            "hf_gist_get",
            {"id": saved.structuredContent["url"], "include_markdown": False},
        )
        assert not meta.isError and meta.structuredContent == saved.structuredContent
        assert "Hello" not in meta.content[0].text


def test_modern_discovery_skill_integrity_and_resource_fallback(client):
    def modern(method, **params):
        return rpc(client, method, params, {**MODERN, "Mcp-Method": method})["result"]

    discovery = modern("server/discover")
    assert "2026-07-28" in discovery["supportedVersions"]
    assert (
        discovery["capabilities"]["extensions"]["io.modelcontextprotocol/skills"] == {}
    )
    listed = modern("skills/list")
    assert listed["resultType"] == "complete"
    [skill] = listed["skills"]
    uri = skill["uri"]
    assert skill == modern("skills/get", uri=uri)["skill"]
    assert uri.endswith("/hf-gist/SKILL.md")
    assert uri in discovery["instructions"]
    advertised = [
        discovery["instructions"],
        json.dumps(modern("tools/list")["tools"]),
        modern("resources/read", uri=uri)["contents"][0]["text"],
    ]
    for text in advertised:
        assert not any(
            name in text.lower()
            for name in ("fast-agent", "read_mcp_skill", "search_tools")
        )
    resources = {item["uri"] for item in modern("resources/list")["resources"]}
    assert resources == {entry["uri"] for entry in skill["resources"]}
    assert any(path.endswith("/scripts/publish.py") for path in resources)
    for file in skill["resources"]:
        [content] = modern("resources/read", uri=file["uri"])["contents"]
        raw = content["text"].encode()
        assert len(raw) == file["size"]
        assert file["digest"] == "sha256:" + sha256(raw).hexdigest()
        if file["uri"] == uri:
            assert (
                yaml.safe_load(content["text"].split("---\n")[1])
                == skill["frontmatter"]
            )
            assert "hf://buckets/" in content["text"]
    assert (
        rpc(client, "resources/read", {"uri": uri + "/../../auth.py"})["error"]["code"]
        == -32002
    )
    assert rpc(client, "skills/get", {"uri": "bad"})["error"]["code"] == -32602


def test_revisioned_crud_and_public_access(client):
    upload = {"name": "runs.csv", "text": "a,b\n1,2"}
    post = call(
        client, "create", title="Run", markdown="[Data](runs.csv)", attachments=[upload]
    )
    assert "markdown" not in post and post["owner"] == "alice"
    assert post["visibility"] == "public" and post["organizations"] == []
    assert call(client, "list") == {"items": [post], "total": 1}
    assert call(client, "list", offset=1)["items"] == []
    assert call(client, "list", user="bob")["total"] == 0
    key = post["id"]
    assert call(client, "stats", id=key) == {"views": 0, "today": 0}
    call(client, "stats", id=key, user="bob", error="403")
    call(client, "update", id=key, if_revision=1, title="No", user="bob", error="403")
    changed = call(
        client,
        "update",
        id=post["uri"],
        if_revision=post["revision"],
        markdown="New",
        remove=["runs.csv"],
    )
    assert changed["revision"] == 2 and not changed["attachments"]
    for method in ("update", "delete"):
        call(client, method, id=key, if_revision=1, error="409")
    assert call(client, "get", id=key, user=None)["markdown"] == "New"
    assert (
        call(client, "get", id=key, user=None, revision=1)["markdown"]
        == "[Data](runs.csv)"
    )
    assert (
        call(client, "file", id=key, user=None, revision=1, name="runs.csv") == upload
    )
    assert call(client, "delete", id=key, if_revision=2) == {"ok": True}
    call(client, "get", id=key, user=None, revision=1, error="404")


def test_protected_reads_follow_current_policy_and_challenge(client):
    upload = {"name": "data.txt", "text": "sample"}
    saved = call(
        client,
        "create",
        title="Report",
        markdown="First",
        slug="run",
        attachments=[upload],
    )
    key = saved["id"]
    pin = saved["url"] + "/r/1"
    protected = call(
        client,
        "update",
        id=key,
        if_revision=1,
        markdown="Second",
        visibility="organization",
        organizations=["other", "TeAm"],
    )
    assert protected["visibility"] == "organization"
    assert protected["organizations"] == ["other", "team"]
    assert call(client, "list")["items"] == [protected]

    for tool, args in [
        ("get", {"id": pin, "include_markdown": False}),
        ("file", {"id": key, "revision": 1, "name": upload["name"], "as_base64": True}),
    ]:
        message = {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "hf_gist_" + tool, "arguments": args},
        }
        for headers in ({}, {"Authorization": "Bearer test-stale"}):
            response = client.post("/mcp", json=message, headers=headers)
            assert response.status_code == 401
            challenge = response.headers["www-authenticate"]
            assert "resource_metadata=" in challenge
            assert ('error="invalid_token"' in challenge) == bool(headers)
        call(client, tool, user="bob", error="403", **args)
        assert (
            client.post(
                "/mcp?auth=required",
                json=message,
                headers={"Authorization": "Bearer test-reader"},
            ).json()["result"]["isError"]
            is False
        )

    doc = call(client, "get", id=pin, user="reader")
    assert doc["markdown"] == "First" and doc["visibility"] == "organization"
    assert doc["organizations"] == protected["organizations"]
    assert call(client, "file", id=pin, name=upload["name"], user="reader") == upload
    changed = call(client, "update", id=key, if_revision=2, title="Revised")
    assert changed["organizations"] == protected["organizations"]
    changed = call(client, "update", id=key, if_revision=3, visibility="authenticated")
    assert changed["organizations"] == []
    assert call(client, "get", id=pin, user="bob")["visibility"] == "authenticated"
    assert call(client, "file", id=pin, user="reader", name=upload["name"]) == upload
    call(client, "update", id=key, if_revision=4, visibility="public")
    assert call(client, "get", id=pin, user=None)["visibility"] == "public"
    assert call(client, "file", id=pin, user=None, name=upload["name"]) == upload


def test_reader_cannot_publish_or_use_owner_tools(client):
    create = {
        "title": "Report",
        "markdown": "Notes",
        "visibility": "organization",
        "organizations": ["team"],
    }
    key = call(client, "create", **create)["id"]
    # An author removed from the allowlist still reads their own report.
    assert call(client, "get", user="retired", id=key)["markdown"] == "Notes"
    for tool, args in [
        ("create", create),
        ("list", {}),
        ("stats", {"id": key}),
        ("update", {"id": key, "if_revision": 1, "visibility": "public"}),
        ("delete", {"id": key, "if_revision": 1}),
    ]:
        call(client, tool, user="retired", error="allowlist", **args)


def test_empty_client_defaults_preserve_visibility(client):
    saved = call(client, "create", title="T", markdown="M", organizations=[])
    assert saved["visibility"] == "public"
    key = saved["id"]
    call(
        client,
        "update",
        id=key,
        if_revision=1,
        visibility="organization",
        organizations=["team"],
    )
    edited = call(
        client,
        "update",
        id=key,
        if_revision=2,
        title="Revised",
        visibility=None,
        organizations=[],
    )
    assert edited["visibility"] == "organization"
    assert edited["organizations"] == ["team"]


def test_reject_inconsistent_policies(client):
    create = {"title": "Report", "markdown": "Notes"}
    key = call(client, "create", **create)["id"]
    for policy in [
        {"organizations": ["team"]},
        {"visibility": "authenticated", "organizations": ["team"]},
        {"visibility": "organization", "organizations": ["@team"]},
        {"visibility": "organization"},
    ]:
        call(client, "create", error="422", **create, **policy)
        call(client, "update", id=key, if_revision=1, error="422", **policy)
    call(
        client,
        "update",
        id=key,
        if_revision=1,
        visibility="private",
        error="Invalid arguments",
    )


def test_image_media_or_composable_upload(client):
    buf = io.BytesIO()
    Image.new("RGB", (2, 2)).save(buf, format="PNG")
    upload = {"name": "chart.png", "data": base64.b64encode(buf.getvalue()).decode()}
    post = call(
        client,
        "create",
        title="PNG",
        markdown="![Plot](chart.png)",
        attachments=[upload],
    )
    args = {"id": post["id"], "revision": 1, "name": upload["name"]}
    media = rpc(client, "tools/call", {"name": "hf_gist_file", "arguments": args})[
        "result"
    ]
    assert media["content"] == [
        {"type": "image", "mimeType": "image/png", "data": upload["data"]}
    ]
    copied = call(client, "file", user=None, as_base64=True, **args)
    assert copied == upload
    assert media["structuredContent"] == {"name": upload["name"]}
    assert call(client, "create", title="Copy", markdown="", attachments=[copied])[
        "attachments"
    ][0]["size"] == len(buf.getvalue())
    assert (
        call(
            client,
            "file",
            user=None,
            id=post["url"],
            name=upload["name"],
            as_base64=True,
        )
        == upload
    )
    assert (
        call(
            client,
            "file",
            user=None,
            id=post["url"] + "/r/1",
            name=upload["name"],
            as_base64=True,
        )
        == upload
    )


def test_reject_unknown_inputs_and_missing_auth(client):
    for name, args in [("list", {}), ("create", {"title": "Hey", "markdown": ""})]:
        response = client.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 1,
                "method": "tools/call",
                "params": {"name": "hf_gist_" + name, "arguments": args},
            },
        )
        assert response.status_code == 401
        assert "resource_metadata=" in response.headers["www-authenticate"]
    call(
        client,
        "create",
        owner="alice",
        title="Hey",
        markdown="",
        error="Invalid arguments",
    )
    call(
        client,
        "create",
        title="Hey",
        markdown="",
        attachments=[{"name": "n.txt", "path": "/tmp/x"}],
        error="local paths are not accepted",
    )
    call(client, "delete", id="whatever", if_revision=True, error="Invalid arguments")
    assert rpc(client, "tools/call", {"name": "unknown"})["error"]["code"] == -32602
    assert rpc(client, "other")["error"]["code"] == -32601
    assert (
        rpc(client, "ping", headers={"Mcp-Method": "tools/call"})["error"]["code"]
        == -32020
    )


def test_named_page_urls_and_revision_pins(client):
    first = call(client, "create", title="Report", markdown="First")
    named = call(
        client,
        "update",
        id=first["url"],
        if_revision=1,
        slug="run-42",
        markdown="Second",
        attachments=[{"name": "rows.csv", "text": "a,b"}],
    )
    assert named["slug"] == "run-42"
    assert named["id"] == first["id"]
    assert named["url"] == BASE + "/@alice/run-42"
    assert call(client, "get", id=named["url"], user=None)["markdown"] == "Second"
    pinned = named["url"] + "/r/1"
    assert call(client, "get", id=pinned + ".md", user=None)["markdown"] == "First"
    assert (
        call(client, "get", id=first["url"] + ".md", user=None)["markdown"] == "Second"
    )
    assert call(client, "get", id=pinned + "#method", user=None)["markdown"] == "First"
    assert (
        call(client, "get", id=first["url"] + "/r/2?source=example")["markdown"]
        == "Second"
    )
    assert (
        call(client, "file", id=named["url"] + "/r/2", name="rows.csv", user=None)[
            "text"
        ]
        == "a,b"
    )
    call(client, "get", id=pinned, revision=2, error="must match")
    call(
        client,
        "get",
        id=named["url"].replace(BASE, BASE + ".invalid"),
        error="not a file or external URL",
    )
    call(
        client,
        "file",
        id=named["attachments"][0]["url"],
        name="rows.csv",
        error="not a file or external URL",
    )
    call(client, "update", id=pinned, if_revision=2, error="unpinned")
    call(client, "delete", id=pinned, if_revision=2, error="unpinned")
    call(
        client,
        "update",
        id=named["url"],
        if_revision=2,
        slug="other",
        error="cannot be changed",
    )
    call(
        client,
        "create",
        title="Bad",
        markdown="",
        slug="not--valid",
        error="Invalid arguments",
    )
    other = call(client, "create", title="Other", markdown="", slug="another-report")
    assert other["url"] == BASE + "/@alice/another-report"
    assert call(client, "delete", id=named["url"], if_revision=2) == {"ok": True}


def test_dataset_rows_mcp_contract_no_auth_or_hub(client, monkeypatch):
    def fetch(query):
        assert query.dataset == "org/data"
        assert query.length == 3 and query.offset == 3 and query.columns == ["label"]
        return ptc.DatasetPage(
            dataset="hf://datasets/org/data",
            config="main",
            split="train",
            offset=query.offset,
            columns=query.columns,
            rows=[{"label": 1}],
            truncated=False,
            url="https://huggingface.co/datasets/org/data/viewer/main/train",
        )

    monkeypatch.setattr(ptc.DatasetQuery, "fetch", fetch)
    page = call(
        client,
        "dataset_rows",
        user=None,
        dataset="hf://datasets/org/data",
        offset=3,
        columns=["label"],
    )
    assert page["rows"] == [{"label": 1}]
    assert "nextOffset" not in page and "total" not in page
    call(
        client,
        "dataset_rows",
        user=None,
        dataset="org/data",
        length=11,
        error="Invalid arguments at length",
    )
    call(
        client,
        "dataset_rows",
        user=None,
        dataset="hf://datasets/org/data@rev",
        error="Invalid arguments at dataset",
    )


def test_stream_limits_and_http_guards(client, monkeypatch):
    assert client.get("/mcp").status_code == 405
    assert (
        client.post("/mcp", json={}, headers={"Origin": "https://other"}).status_code
        == 403
    )
    assert client.post("/mcp", content=b"{}").status_code == 415
    assert (
        client.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}
        ).status_code
        == 202
    )
    headers = {"content-type": "application/json"}
    monkeypatch.setattr(ptc, "MAX_PUBLIC", 8)
    monkeypatch.setattr(ptc, "MAX_REQUEST", 64)

    def chunks(data):
        return iter([data[:8], data[8:]])

    data = b'{"jsonrpc":"2.0","id":1,"method":"ping"}'
    # A large first publish must be able to step up before buffering the body.
    response = client.post("/mcp", headers=headers, content=chunks(data))
    assert response.status_code == 401
    assert "resource_metadata=" in response.headers["www-authenticate"]
    assert (
        client.post(
            "/mcp",
            headers={**headers, "Authorization": "Bearer invalid"},
            content=chunks(data),
        ).status_code
        == 401
    )
    for endpoint in ("/mcp", "/mcp?auth=required"):
        response = client.post(
            endpoint,
            headers={**headers, "Authorization": "Bearer test-reader"},
            content=chunks(data),
        )
        assert response.status_code == 403
    assert (
        client.post("/mcp", headers={**headers, **BEARER}, content=chunks(data)).json()[
            "result"
        ]
        == {}
    )
    assert (
        client.post(
            "/mcp", headers={**headers, **BEARER}, content=chunks(b"x" * 65)
        ).status_code
        == 413
    )


def test_companion_posts_local_files_without_echoing_them(
    client, tmp_path, monkeypatch, capsys
):
    main = runpy.run_path(
        str(Path(ptc.__file__).parent / "skills/hf-gist/scripts/publish.py")
    )["main"]

    def send(request, timeout):
        assert request.full_url == "https://evalstate-hf-gist.hf.space/mcp"
        resp = client.post("/mcp", content=request.data, headers=request.headers)
        return io.BytesIO(resp.content)

    monkeypatch.setitem(
        main.__globals__, "build_opener", lambda handler: Mock(open=send)
    )
    monkeypatch.setenv("HF_TOKEN", "test-alice")
    markdown = tmp_path / "report.md"
    text = tmp_path / "data.txt"
    markdown.write_text("[Data](data.txt)")
    text.write_text("private-test-string" * 10000)
    main(["--title", "Report", "--markdown", str(markdown), "--attach", str(text)])
    output = capsys.readouterr().out
    assert (
        "test-alice" not in output
        and "private-test-string" not in output
        and len(output) < 400
    )
    post = json.loads(output)
    assert (
        call(client, "get", id=post["uri"])["attachments"][0]["size"]
        == text.stat().st_size
    )
    assert post["visibility"] == "public" and post["organizations"] == []
    update = ["--id", post["id"], "--if-revision"]
    with pytest.raises(SystemExit):
        main([*update, "1", "--visibility", "organization"])
    with pytest.raises(SystemExit):
        main([*update, "1", "--organization", "team"])
    main(
        [
            *update,
            "1",
            "--visibility",
            "organization",
            "--organization",
            "team",
            "--organization",
            "other",
        ]
    )
    assert json.loads(capsys.readouterr().out)["organizations"] == ["team", "other"]
    main([*update, "2", "--remove", "data.txt"])
    saved = json.loads(capsys.readouterr().out)
    assert saved["revision"] == 3 and saved["visibility"] == "organization"
    assert saved["organizations"] == ["team", "other"]
