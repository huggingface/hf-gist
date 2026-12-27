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
        return {"Bearer test-alice": "alice", "Bearer test-bob": "bob"}.get(value)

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
        assert len(tools) == 7
        assert all(t.outputSchema for t in tools.values())
        assert tools["hf_gist_delete"].annotations.destructiveHint
        assert tools["hf_gist_get"].annotations.readOnlyHint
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
    assert call(client, "create", title="Copy", markdown="", attachments=[copied])[
        "attachments"
    ][0]["size"] == len(buf.getvalue())


def test_reject_unknown_inputs_and_missing_auth(client):
    call(client, "list", user=None, error="401")
    call(client, "create", user=None, title="Hey", markdown="", error="401")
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
        error="Invalid arguments",
    )
    call(client, "delete", id="whatever", if_revision=True, error="Invalid arguments")
    assert rpc(client, "tools/call", {"name": "unknown"})["error"]["code"] == -32602
    assert rpc(client, "other")["error"]["code"] == -32601
    assert (
        rpc(client, "ping", headers={"Mcp-Method": "tools/call"})["error"]["code"]
        == -32020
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
    assert client.post("/mcp", headers=headers, content=chunks(data)).status_code == 413
    assert (
        client.post(
            "/mcp",
            headers={**headers, "Authorization": "Bearer invalid"},
            content=chunks(data),
        ).status_code
        == 401
    )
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
    main(["--id", post["id"], "--if-revision", "1", "--remove", "data.txt"])
    assert json.loads(capsys.readouterr().out)["revision"] == 2
