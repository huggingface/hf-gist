import base64
import io
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import HTTPException
from PIL import Image

from gist.store import Store

BASE = "https://example.org"


@pytest.fixture
def store(tmp_path):
    return Store(tmp_path, BASE)


def upload(name, data=b"hello"):
    return {"name": name, "data": base64.b64encode(data).decode()}


def error(code, fn, *args, **kwargs):
    with pytest.raises(HTTPException) as exc:
        fn(*args, **kwargs)
    assert exc.value.status_code == code
    assert isinstance(exc.value.detail, str)


def test_owner_list_history_and_absolute_urls(store, tmp_path):
    first = store.create("alice", "First", "Hi", [upload("one.txt")])
    id = first["id"]
    url = f"{BASE}/g/{id}"
    assert first == {
        "id": id,
        "url": url,
        "uri": f"hf-gist://{id}",
        "owner": "alice",
        "title": "First",
        "markdown": "Hi",
        "revision": 1,
        "createdAt": first["createdAt"],
        "updatedAt": first["createdAt"],
        "attachments": [
            {
                "name": "one.txt",
                "url": f"{url}/r/1/files/one.txt",
                "size": 5,
                "mime": "text/plain",
            }
        ],
    }
    assert datetime.fromisoformat(first["createdAt"]).tzinfo == UTC
    second = store.create("alice", "Second", "")
    store.create("bob", "Other", "")
    error(403, store.update, "bob", id, 1, markdown="no")
    error(403, store.delete, "bob", id, 1)
    error(401, store.create, "", "title", "")
    assert store.get(id) == first
    new = store.update("alice", id, 1, title="New")
    assert new["revision"] == 2 and new["markdown"] == "Hi"
    assert new["createdAt"] == first["createdAt"]
    assert new["attachments"][0]["url"] == f"{url}/r/2/files/one.txt"
    for s in (store, Store(tmp_path, BASE)):
        assert s.get(id) == new
        assert s.get(id, 1) == first
        assert s.list("alice") == [
            {k: v for k, v in item.items() if k != "markdown"} for item in (new, second)
        ]
        assert s.list("nobody") == []
        error(403, s.update, "bob", id, 2)
        error(409, s.update, "alice", id, 1)
        error(409, s.delete, "alice", id, 1)
        error(404, s.get, id, 3)
        error(404, s.get, "../no")
    moved = Store(tmp_path, "https://other.example/").get(id)
    assert moved["attachments"][0]["url"].startswith("https://other.example/g/")


def test_attachment_history(store, tmp_path):
    a, b = upload("a.csv", b"x,y"), upload("b.md")
    id = store.create("alice", "T", "M", [a, b])["id"]
    store.update("alice", id, 1, markdown="", attachments=[upload("c.json", b"{}")])
    latest = store.update(
        "alice", id, 2, attachments=[upload("a.csv")], remove=["b.md"]
    )
    assert latest["title"] == "T" and latest["markdown"] == ""
    for s in (store, Store(tmp_path, BASE)):
        assert s.get(id) == latest
        assert s.file(id, 1, "a.csv") == s.file(id, 2, "a.csv") == (b"x,y", "text/csv")
        assert s.file(id, 3, "a.csv") == (b"hello", "text/csv")
        assert s.file(id, 2, "b.md") == (b"hello", "text/markdown")
        assert s.file(id, 3, "c.json") == (b"{}", "application/json")
        error(404, s.file, id, 3, "b.md")
        error(404, s.file, id, 1, "c.json")
        error(404, s.file, id, 3, "../a.csv")


@pytest.mark.parametrize(
    "ext,fmt",
    [
        ("PNG", "PNG"),
        ("jpg", "JPEG"),
        ("jpeg", "JPEG"),
        ("webp", "WEBP"),
        ("gif", "GIF"),
    ],
)
def test_image_type(store, ext, fmt):
    stream = io.BytesIO()
    Image.new("RGB", (2, 2)).save(stream, fmt)
    name = f"fig.1.{ext}"
    raw = stream.getvalue()
    doc = store.create("a", "Image", "", [upload(name, raw)])
    assert store.file(doc["id"], 1, name) == (raw, f"image/{fmt.lower()}")
    other = "bad.gif" if fmt == "PNG" else "bad.png"
    error(422, store.create, "a", "Image", "", [upload(other, raw)])


@pytest.mark.parametrize(
    "attachments",
    [
        None,
        "file",
        [{}],
        [None],
        [{"name": "f.txt", "data": "AA=A"}],
        [upload("f.txt"), upload("f.txt")],
        [upload("invalid.png")],
        [upload("binary.txt", b"\xff")],
        [upload("bad.svg")],
        [upload("a.html")],
        [upload("../escape.md")],
        [upload("/escape.txt")],
        [upload("a?.txt")],
        [upload("bad\\path.txt")],
        [upload("noext")],
    ],
)
def test_bad_attachment(store, attachments):
    error(422, store.create, "a", "Title", "", attachments)
    assert store.list("a") == []


def test_limits_include_retained_files(store):
    files = [upload(f"{i}.txt", b"") for i in range(20)]
    id = store.create("a", "T" * 160, "é" * 262144, files)["id"]
    for title in ("", " ", None, "T" * 161):
        error(422, store.create, "a", title, "")
    error(422, store.update, "a", id, True)
    error(422, store.update, "a", id, 1, remove=["../x.txt"])
    error(413, store.update, "a", id, 1, markdown="é" * 262144 + "!")
    error(422, store.update, "a", id, 1, attachments=[upload("more.txt")])
    raw = b"x" * (8 * 1024 * 1024)
    error(413, store.update, "a", id, 1, attachments=[upload("0.txt", raw + b"x")])
    store.update("a", id, 1, attachments=[upload("0.txt", raw), upload("1.txt", raw)])
    error(413, store.update, "a", id, 2, attachments=[upload("2.txt")])
    updated = store.update("a", id, 2, attachments=[upload("2.txt")], remove=["1.txt"])
    assert len(updated["attachments"]) == 19 and updated["revision"] == 3


def test_simultaneous_updates(store, tmp_path):
    id = store.create("a", "T", "M")["id"]
    barrier = Barrier(8)

    def race(n):
        barrier.wait(timeout=5)
        try:
            return store.update("a", id, 1, markdown=str(n))
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(race, range(8)))
    assert results.count(409) == 7
    assert store.get(id) in results
    assert Store(tmp_path, BASE).get(id) == store.get(id)


def test_interrupted_publication(store, tmp_path, monkeypatch):
    first = store.create("a", "T", "M", [upload("old.txt")])
    id = first["id"]
    original = Path.write_text

    def interrupted(path, text, **kwargs):
        original(path, text[:10], **kwargs)
        raise OSError("interrupted write")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", interrupted)
        with pytest.raises(OSError):
            store.update("a", id, 1, attachments=[upload("new.txt")])
    assert store.get(id) == first
    recovered = Store(tmp_path, BASE)
    assert recovered.get(id) == first
    error(404, recovered.get, id, 2)
    assert recovered.update("a", id, 1, markdown="fixed")["revision"] == 2
    assert Store(tmp_path, BASE).get(id, 1) == first


@pytest.mark.parametrize("persisted", [True, False])
def test_uncertain_commit_blocks_retry_until_restart(
    store, tmp_path, monkeypatch, persisted
):
    first = store.create("a", "T", "M")
    id = first["id"]
    write = Path.write_bytes

    def uncertain(path, data):
        assert path.parent == tmp_path / "commits"
        if persisted:
            write(path, data)
        raise OSError("close failed")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_bytes", uncertain)
        with pytest.raises(OSError, match="close failed"):
            store.update("a", id, 1, markdown="draft")
    error(404, store.update, "a", id, 1, markdown="retry")
    error(404, store.get, id)
    assert store.list("a") == []

    recovered = Store(tmp_path, BASE)
    if persisted:
        assert recovered.get(id)["markdown"] == "draft"
        error(409, recovered.update, "a", id, 1)
    else:
        assert recovered.get(id) == first
    latest = recovered.update("a", id, 2 if persisted else 1, markdown="fixed")
    assert Store(tmp_path, BASE).get(id) == latest


def test_duplicate_revision_hides_only_ambiguous_gist(store, tmp_path, caplog):
    id = store.create("a", "T", "M")["id"]
    store.update("a", id, 1, markdown="next")
    other = store.create("a", "Other", "")
    marker = next((tmp_path / "commits").glob(f"*.{id}.1.*"))
    marker.with_suffix("." + "0" * 32).write_bytes(b"1")

    recovered = Store(tmp_path, BASE)
    assert id in caplog.text
    assert [doc["id"] for doc in recovered.list("a")] == [other["id"]]
    error(404, recovered.get, id)
    error(404, recovered.get, id, 1)
    error(404, recovered.update, "a", id, 2)


@pytest.mark.parametrize("outage", [True, False])
def test_delete_hides_every_revision_and_retries_cleanup(
    store, tmp_path, monkeypatch, caplog, outage
):
    id = store.create("a", "T", "M", [upload("x.txt")])["id"]
    store.update("a", id, 1, title="new")
    folder = tmp_path / "objects" / id

    def unavailable(path):
        assert path == folder
        raise OSError("bucket unavailable")

    with monkeypatch.context() as patch:
        if outage:
            patch.setattr("gist.store.shutil.rmtree", unavailable)
        store.delete("a", id, 2)
        if outage:
            assert id in caplog.text and "bucket unavailable" in caplog.text
        assert folder.exists() == outage
        restarted = Store(tmp_path, BASE)
        assert folder.exists() == outage
    recovered = Store(tmp_path, BASE)
    assert not folder.exists()
    assert (tmp_path / "commits" / f"{id}.deleted").exists()
    for s in (store, restarted, recovered, Store(tmp_path, BASE)):
        assert s.list("a") == []
        error(404, s.get, id)
        error(404, s.get, id, 1)
        error(404, s.file, id, 1, "x.txt")
        error(404, s.update, "a", id, 2)
        error(404, s.delete, "a", id, 2)


def test_warm_reads_cached_and_isolated(store, tmp_path, monkeypatch):
    first = store.create("a", "T", "M", [upload("x.txt")])
    id = first["id"]
    restarted = Store(tmp_path, BASE)
    restarted.get(id)["attachments"][0].clear()
    restarted.file(id, 1, "x.txt")
    restarted.list("a")[0]["attachments"].clear()
    monkeypatch.setattr(Path, "read_bytes", lambda *_: pytest.fail("unexpected read"))
    for s in (store, restarted):
        assert s.get(id) == first
        assert s.file(id, 1, "x.txt") == (b"hello", "text/plain")
        assert s.list("a")[0]["attachments"] == first["attachments"]
