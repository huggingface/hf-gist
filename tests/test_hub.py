from functools import partial

import httpx
import pytest
from fastapi import HTTPException

from gist.hub import Hub


@pytest.fixture
async def previews(monkeypatch):
    calls = []
    responses = {}

    def load(request):
        assert not {"authorization", "cookie"}.intersection(request.headers)
        calls.append(str(request.url))
        return responses[request.url.path]

    monkeypatch.setattr(
        httpx,
        "AsyncClient",
        partial(httpx.AsyncClient, transport=httpx.MockTransport(load)),
    )
    hub = Hub()
    yield hub, responses, calls
    await hub.close()


async def test_public_site_metadata(previews):
    hub, responses, calls = previews
    responses["/api/papers/2405.02730"] = httpx.Response(
        200,
        json={
            "title": "Paper\n title",
            "summary": "x" * 500,
            "authors": [{"name": "A"}, {"name": "B", "hidden": True}, {"name": "C"}],
            "publishedAt": "2024-05-01T12:00:00Z",
            "upvotes": 1234,
        },
    )
    responses["/api/collections/org/group-1"] = httpx.Response(
        200,
        json={
            "private": False,
            "title": "Group",
            "description": "Some resources",
            "owner": {"name": "org"},
            "items": [{"id": "org/demo"}],
            "lastUpdated": "2026-01-01T00:00:00Z",
            "upvotes": 0,
            "shareUrl": "https://example.org/",
        },
    )
    for _ in range(2):
        assert await hub.load("paper", "2405.02730") == {
            "title": "Paper title",
            "kind": "paper",
            "description": "x" * 220,
            "fields": {
                "Authors": "A, C",
                "Published": "2024-05-01",
                "Upvotes": "1,234",
            },
        }
        assert await hub.load("collection", "org/group-1") == {
            "title": "Group",
            "kind": "collection",
            "description": "Some resources",
            "fields": {
                "Owner": "org",
                "Items": "1",
                "Updated": "2026-01-01",
                "Upvotes": "0",
            },
        }
    assert calls == [
        "https://huggingface.co/api/papers/2405.02730",
        "https://huggingface.co/api/collections/org/group-1",
    ]


async def test_invalid_site_ids_never_fetched(previews):
    hub, _, calls = previews
    for kind, resource in [
        ("paper", "trending"),
        ("paper", "2405.02730/path"),
        ("collection", "owner"),
        ("collection", "owner/../x"),
        ("collection", "owner/a?query"),
        ("collection", "owner/" + "x" * 1024),
    ]:
        with pytest.raises(HTTPException) as exc:
            await hub.load(kind, resource)
        assert exc.value.status_code == 400
    assert not calls


@pytest.mark.parametrize(
    "response",
    [
        httpx.Response(200, json={"title": "Private", "private": True}),
        httpx.Response(200, json={"title": ["Bad"]}),
        httpx.Response(200, json={"title": "x" * 1048576}),
        httpx.Response(307, headers={"location": "https://example.org/"}),
    ],
)
async def test_failed_site_previews_cached(previews, response):
    hub, responses, calls = previews
    responses["/api/collections/org/group-1"] = response
    for _ in range(2):
        with pytest.raises(HTTPException) as exc:
            await hub.load("collection", "org/group-1")
        assert exc.value.status_code == 404
    assert calls == ["https://huggingface.co/api/collections/org/group-1"]
