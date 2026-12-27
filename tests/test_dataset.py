import httpx
import pytest
from fastapi import HTTPException
from pydantic import ValidationError

from gist.dataset import DatasetQuery, _fetch


@pytest.fixture
def viewer(monkeypatch):
    requests = []

    def load(request):
        assert request.url.host == "datasets-server.huggingface.co"
        assert not {"authorization", "cookie"}.intersection(request.headers)
        requests.append(request)
        q = request.url.params
        if request.url.path == "/splits":
            return httpx.Response(
                200,
                json={
                    "splits": [
                        {"config": "en", "split": "train"},
                        {"config": "fr", "split": "test"},
                    ]
                },
            )
        if q["dataset"] == "owner/nodata":
            return httpx.Response(404)
        if q["dataset"] == "owner/large":
            return httpx.Response(200, content=b"x" * 1048577)
        return httpx.Response(
            200,
            json={
                "features": [
                    {"name": name} for name in ["text", "count", "flag", "label"]
                ],
                "num_rows_total": 5,
                "rows": [
                    {
                        "row": {
                            "text": "a" * 4096,
                            "count": i,
                            "flag": True,
                            "label": None,
                        },
                        "truncated_cells": [],
                    }
                    for i in range(
                        int(q["offset"]), min(int(q["offset"]) + int(q["length"]), 5)
                    )
                ],
            },
        )

    transport = httpx.MockTransport(load)
    original = httpx.Client
    monkeypatch.setattr(
        httpx, "Client", lambda **kw: original(transport=transport, **kw)
    )
    _fetch.cache_clear()
    yield requests
    _fetch.cache_clear()


def test_auto_select_and_page(viewer):
    query = DatasetQuery(
        dataset="hf://datasets/owner/demo",
        split="test",
        offset=1,
        length=2,
        columns=["count", "flag", "label"],
    )
    sample = query.fetch()
    assert sample.config == "fr" and sample.total == 5
    assert sample.rows[0] == {"count": 1, "flag": True, "label": None}
    assert sample.nextOffset == 3 and not sample.truncated
    assert sample.url.endswith("/viewer/fr/test")
    assert query.fetch() == sample
    assert len(viewer) == 2
    end = DatasetQuery(
        dataset="owner/demo", offset=3, config="fr", split="test"
    ).fetch()
    assert end.truncated and end.rows[0]["text"].endswith("…")
    assert end.nextOffset is None
    assert len(viewer) == 3


def test_limits_and_bad_inputs(viewer):
    for opts in (
        {"offset": -1},
        {"length": 11},
        {"columns": ["foo"] * 9},
        {"dataset": "https://other.example/"},
        {"dataset": "hf://datasets/o/r@rev"},
        {"dataset": "hf://datasets/a/file/sample"},
    ):
        with pytest.raises(ValidationError):
            DatasetQuery(**{"dataset": "o/r", **opts})
    assert not viewer
    for repo, status in (("nodata", 404), ("large", 413), ("demo", 422)):
        with pytest.raises(HTTPException) as exc:
            DatasetQuery(dataset="owner/" + repo, columns=["invalid"]).fetch()
        assert exc.value.status_code == status
