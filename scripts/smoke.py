"""Exercise the live Space through MCP and the public reader. Deletes only its own test."""

import base64
import io
from time import perf_counter

import httpx
from huggingface_hub import get_token
from PIL import Image

BASE = "https://evalstate-hf-gist.hf.space"
client = httpx.Client(base_url=BASE, timeout=45)
token = get_token()
assert token, "Run hf auth login first"
auth = {"Authorization": "Bearer " + token}


def rpc(method, params=None, headers=None):
    r = client.post(
        "/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}},
        headers=headers,
    )
    r.raise_for_status()
    assert "result" in r.json(), r.text[:400]
    return r.json()["result"]


def tool(name, **args):
    data = rpc("tools/call", {"name": "hf_gist_" + name, "arguments": args}, auth)
    assert not data.get("isError"), data["content"][0]["text"][:400]
    return data["structuredContent"]


def smoke():
    meta = rpc(
        "initialize",
        {
            "protocolVersion": "2025-11-25",
            "capabilities": {},
            "clientInfo": {"name": "smoke", "version": "1"},
        },
    )
    print(meta["serverInfo"])
    skill = rpc("skills/list")["skills"][0]
    print("skill", skill["uri"], len(skill["resources"]))
    assert (
        ":::metrics"
        in rpc("resources/read", {"uri": skill["uri"]})["contents"][0]["text"]
        or len(skill["resources"]) >= 2
    )
    assert len(rpc("tools/list")["tools"]) >= 7
    assert client.get("/api/gists").status_code == 401
    assert client.get("/api/me", headers=auth).json()["owner"] == "evalstate"
    buf = io.BytesIO()
    Image.new("RGB", (33, 27), "gold").save(buf, "PNG")
    doc = tool(
        "create",
        title="hf-gist deployment check",
        markdown="![Gold](gold.png)\n\nhf://models/openai-community/gpt2",
        attachments=[
            {"name": "gold.png", "data": base64.b64encode(buf.getvalue()).decode()}
        ],
    )
    url = doc["url"]
    assert url.startswith(BASE + "/g/")
    print("Created", url)
    try:
        assert doc["owner"] == "evalstate"
        assert any(x["id"] == doc["id"] for x in tool("list")["items"])
        anon = client.get(url, headers={"User-Agent": "Mozilla/5.0 (mobile)"})
        assert (
            anon.status_code == 200
            and "hub-link" in anon.text
            and "og:image" in anon.text
        ), anon.text[:220]
        assert client.get(doc["attachments"][0]["url"]).content == buf.getvalue()
        assert client.get(url + "/r/1/card.png").headers["content-type"] == "image/png"
        doc = tool("update", id=doc["uri"], if_revision=1, markdown="# Updated")
        assert doc["revision"] == 2
        assert tool("get", id=doc["id"])["markdown"] == "# Updated"
        assert client.get(url + "/r/1").text.find("gold.png") > 0
        assert "Updated" in client.get(url).text
        stats = tool("stats", id=doc["id"])
        print(stats)
        assert stats["views"] >= 1
        response = client.get(
            "/api/hub", params={"kind": "model", "id": "openai-community/gpt2"}
        )
        assert response.status_code == 200, response.text[:200]
        print(response.json()["fields"])
        ms = []
        for i in range(6):
            now = perf_counter()
            assert client.get(url).status_code == 200
            ms.append(round(1000 * (perf_counter() - now)))
        print("warm GET ms", ms)
    finally:
        tool("delete", id=doc["id"], if_revision=doc["revision"])
        assert client.get(url).status_code == 404
        print("Deleted test gist.")


if __name__ == "__main__":
    smoke()
