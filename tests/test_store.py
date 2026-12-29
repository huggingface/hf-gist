import base64
import io
import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Barrier

import pytest
from fastapi import HTTPException
from PIL import Image

from gist.access import Viewer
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


def test_store_timings_exclude_content_and_reads(store, tmp_path, caplog, monkeypatch):
    caplog.set_level("INFO", logger="gist.store")
    clock = iter([0, 0.125, 1, 1.25, 2, 2.5])
    monkeypatch.setattr("gist.store.perf_counter", lambda: next(clock))

    doc = store.create("alice", "Title", "Body", [upload("one.txt")], slug="report")
    store.update("alice", doc["id"], 1, markdown="Edit")
    recovered = Store(tmp_path, BASE)
    recovered.get(doc["id"])
    recovered.file(doc["id"], 1, "one.txt")
    recovered.list("alice")

    assert caplog.messages == [
        "Publication: revision=1 uploads=1 duration_ms=125.00",
        "Publication: revision=2 uploads=0 duration_ms=250.00",
        "Index recovery: entries=2 active=1 duration_ms=500.00",
    ]


def test_owner_list_history_and_absolute_urls(store, tmp_path):
    first = store.create("alice", "First", "Hi", [upload("one.txt")])
    id = first["id"]
    url = f"{BASE}/g/{id}"
    assert first == {
        "id": id,
        "url": url,
        "uri": f"hf-gist://{id}",
        "owner": "alice",
        "slug": None,
        "visibility": "public",
        "organizations": [],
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


def test_latest_access_controls_every_revision_and_file(store, tmp_path):
    first = store.create("alice", "First", "Hi", [upload("one.txt")])
    id = first["id"]
    member = Viewer("bob", frozenset({"team"}))
    outsider = Viewer("carol", frozenset({"other"}), publisher=True)
    policy = {"visibility": "organization", "organizations": ["team"]}
    second = store.update("alice", id, 1, title="New", **policy)
    error(403, store.update, member.name, id, 2, visibility="public")
    error(409, store.update, "alice", id, 1, visibility="public")
    for s in (store, Store(tmp_path, BASE)):
        for viewer, status in ((None, 401), (outsider, 403)):
            error(status, s.get, id, viewer=viewer)
            error(status, s.get, id, 1, viewer=viewer)
            error(status, s.file, id, 1, "one.txt", viewer=viewer)
            error(status, s.file, id, 2, "one.txt", viewer=viewer)
        for viewer in (Viewer("alice"), member):
            assert s.get(id, viewer=viewer) == second
            assert s.get(id, 1, viewer=viewer) == {**first, **policy}
            assert s.file(id, 1, "one.txt", viewer=viewer) == (b"hello", "text/plain")

    third = store.update("alice", id, 2, visibility="authenticated")
    assert third["organizations"] == []
    error(401, store.get, id, 2)
    error(401, store.file, id, 1, "one.txt")
    assert store.get(id, 1, viewer=Viewer("dave"))["visibility"] == "authenticated"
    assert store.file(id, 2, "one.txt", viewer=outsider)[0] == b"hello"

    store.update("alice", id, 3, visibility="public")
    recovered = Store(tmp_path, BASE)
    assert recovered.get(id, 2) == {
        **second,
        "visibility": "public",
        "organizations": [],
    }
    assert recovered.file(id, 2, "one.txt")[0] == b"hello"


def test_organization_lists_are_normalized_preserved_and_isolated(store, tmp_path):
    names = ["Team-A", "TEAM-B", "team-a"]
    first = store.create("a", "T", "", visibility="organization", organizations=names)
    assert first["organizations"] == ["team-a", "team-b"]
    id = first["id"]
    names.clear()
    first["organizations"].append("other")
    updated = store.update("a", id, 1, markdown="Edit")
    assert updated["organizations"] == ["team-a", "team-b"]
    updated["organizations"].clear()
    member = Viewer("reader", frozenset({"team-b"}))
    for s in (store, Store(tmp_path, BASE)):
        s.get(id, 1, viewer=member)["organizations"].append("other")
        s.list("a")[0]["organizations"].clear()
        error(403, s.get, id, viewer=Viewer("reader", frozenset({"other"})))
        latest = s.get(id, viewer=member)
        assert latest["visibility"] == "organization"
        assert latest["organizations"] == ["team-a", "team-b"]
        assert s.list("a") == [{k: v for k, v in latest.items() if k != "markdown"}]


@pytest.mark.parametrize(
    "policy",
    [
        {"organizations": ["team"]},
        {"visibility": "unknown"},
        {"visibility": "public", "organizations": ["team"]},
        {"visibility": "authenticated", "organizations": ["team"]},
        {"visibility": "organization"},
        {"visibility": "organization", "organizations": ["@team"]},
        {"visibility": "organization", "organizations": ["team"] * 21},
    ],
)
def test_invalid_policy_does_not_publish(store, policy):
    error(422, store.create, "a", "T", "", **policy)
    assert store.list("a") == []
    first = store.create(
        "a", "T", "", visibility="organization", organizations=["team"]
    )
    error(422, store.update, "a", first["id"], 1, **policy)
    assert store.get(first["id"], viewer=Viewer("a")) == first


@pytest.mark.parametrize(
    "policy",
    [
        {"organizations": []},
        {"visibility": None, "organizations": []},
        {"visibility": "public"},
        {"visibility": "public", "organizations": None},
        {"visibility": "unknown", "organizations": []},
        {"visibility": "organization", "organizations": []},
        {"visibility": "organization", "organizations": ["@team"]},
    ],
)
def test_corrupt_latest_policy_blocks_old_revisions_and_files(store, tmp_path, policy):
    id = store.create("a", "T", "", [upload("one.txt")])["id"]
    store.update("a", id, 1, visibility="authenticated")
    folder = tmp_path / "objects" / id
    path = next(
        p for p in folder.glob("*.json") if json.loads(p.read_bytes())["revision"] == 2
    )
    doc = json.loads(path.read_bytes())
    del doc["visibility"], doc["organizations"]
    path.write_text(json.dumps({**doc, **policy}))

    recovered = Store(tmp_path, BASE)
    error(503, recovered.get, id)
    error(503, recovered.get, id, 1)
    error(503, recovered.file, id, 1, "one.txt")
    assert recovered.list("a") == []


def test_slug_create_is_scoped_and_never_reused(store, tmp_path):
    slug = "v2-" + "x" * 61
    first = store.create("alice", "First", "", [upload("one.txt")], slug=slug)
    id = first["id"]
    assert first["slug"] == slug
    assert first["url"] == f"{BASE}/@alice/{slug}"
    assert first["uri"] == f"hf-gist://{id}"
    assert first["attachments"][0]["url"] == f"{BASE}/g/{id}/r/1/files/one.txt"
    assert len(next((tmp_path / "commits").iterdir()).name.encode()) <= 255
    bob = store.create("bob", "Second", "", slug=slug)
    error(409, store.create, "alice", "Duplicate", "", slug=slug)
    store.delete("alice", id, 1)
    for s in (store, Store(tmp_path, BASE)):
        assert s.resolve("bob", slug) == bob["id"]
        assert s.get(bob["id"]) == bob
        error(404, s.resolve, "alice", slug)
        error(404, s.get, id)
        error(409, s.create, "alice", "No reuse", "", slug=slug)
        other = s.create("alice", "Other", "")
        error(409, s.update, "alice", other["id"], 1, slug=slug)


@pytest.mark.parametrize(
    "slug", ["", "A", "é", "a_b", "a--b", "-a", "a-", " a", "a/", "a\n", "x" * 65, 1]
)
def test_invalid_slug(store, slug):
    error(422, store.create, "a", "T", "", slug=slug)
    first = store.create("a", "T", "")
    error(422, store.update, "a", first["id"], 1, slug=slug)
    error(404, store.resolve, "a", slug)
    assert store.get(first["id"]) == first


def test_slug_can_be_set_on_legacy_gist(tmp_path, store):
    first = store.create("a", "T", "", [upload("one.txt")])
    id = first["id"]
    manifest = next((tmp_path / "objects" / id).glob("*.json"))
    legacy = json.loads(manifest.read_bytes())
    del legacy["slug"], legacy["visibility"], legacy["organizations"]
    manifest.write_text(json.dumps(legacy))

    recovered = Store(tmp_path, BASE)
    assert recovered.get(id) == first
    error(404, recovered.resolve, "a", "new-slug")
    error(404, recovered.resolve, None, "new-slug")
    error(403, recovered.update, "alice", id, 1, slug="new-slug")
    second = recovered.update("a", id, 1, slug="new-slug")
    assert second["id"] == id
    assert second["url"] == f"{BASE}/@a/new-slug"
    assert second["attachments"][0]["url"] == f"{BASE}/g/{id}/r/2/files/one.txt"
    error(409, recovered.update, "a", id, 2, slug="different")
    assert recovered.update("a", id, 2, slug="new-slug")["revision"] == 3
    latest = recovered.update("a", id, 3, slug=None)
    for s in (recovered, Store(tmp_path, BASE)):
        assert s.resolve("a", "new-slug") == id
        assert s.get(id, 1) == {**first, "slug": "new-slug", "url": second["url"]}
        assert s.get(id, 2) == second
        assert s.get(id) == latest and latest["slug"] == "new-slug"
        assert s.list("a") == [{k: v for k, v in latest.items() if k != "markdown"}]


def test_simultaneous_slug_claims(store, tmp_path):
    base = store.create("a", "T", "")
    barrier = Barrier(8)

    def race(n):
        barrier.wait(timeout=5)
        try:
            if n == 0:
                return store.update("a", base["id"], 1, slug="shared")
            return store.create("a", str(n), "", slug="shared")
        except HTTPException as exc:
            return exc.status_code

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(race, range(8)))
    assert results.count(409) == 7
    id = store.resolve("a", "shared")
    assert Store(tmp_path, BASE).resolve("a", "shared") == id
    assert store.get(id) in results


def test_interrupted_manifest_releases_slug(store, monkeypatch):
    first = store.create("a", "T", "")

    def fail(*args, **kwargs):
        raise OSError("manifest write failed")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", fail)
        with pytest.raises(OSError, match="manifest write failed"):
            store.update("a", first["id"], 1, slug="available")
    assert store.get(first["id"]) == first
    error(404, store.resolve, "a", "available")
    second = store.create("a", "Second", "", slug="available")
    assert store.resolve("a", "available") == second["id"]


@pytest.mark.parametrize("persisted", [True, False])
def test_uncertain_slug_claim_is_held_until_restart(
    store, tmp_path, monkeypatch, persisted
):
    first = store.create("a", "T", "")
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
            store.update("a", id, 1, slug="maybe")
    error(404, store.resolve, "a", "maybe")
    error(409, store.create, "a", "Conflict", "", slug="maybe")
    recovered = Store(tmp_path, BASE)
    if persisted:
        assert recovered.resolve("a", "maybe") == id
        assert recovered.get(id)["slug"] == "maybe"
        error(409, recovered.create, "a", "Conflict", "", slug="maybe")
    else:
        assert recovered.get(id) == first
        new = recovered.create("a", "New", "", slug="maybe")
        assert recovered.resolve("a", "maybe") == new["id"]


@pytest.mark.parametrize("field", ["id", "key", "slug", "missing-slug"])
def test_tampered_manifest_does_not_hide_other_gists(store, tmp_path, field):
    doc = store.create("a", "T", "", [upload("one.txt")], slug="original")
    other = store.create("a", "Other", "", [upload("one.txt")])
    manifest = next((tmp_path / "objects" / doc["id"]).glob("*.json"))
    corrupted = json.loads(manifest.read_bytes())
    if field == "key":
        corrupted["attachments"][0]["key"] = "../" + other["id"]
    elif field == "missing-slug":
        del corrupted["slug"]
    else:
        corrupted[field] = other["id"] if field == "id" else "different"
    manifest.write_text(json.dumps(corrupted))

    recovered = Store(tmp_path, BASE)
    assert recovered.resolve("a", "original") == doc["id"]
    error(404, recovered.resolve, "a", "different")
    error(503, recovered.get, doc["id"])
    error(503, recovered.file, doc["id"], 1, "one.txt")
    assert recovered.list("a") == [{k: v for k, v in other.items() if k != "markdown"}]
    assert recovered.get(other["id"]) == other
    assert recovered.file(other["id"], 1, "one.txt") == (b"hello", "text/plain")


def test_truncated_blob_does_not_hide_other_gists(store, tmp_path):
    doc = store.create("a", "T", "", [upload("one.txt")])
    other = store.create("a", "Other", "", [upload("one.txt")])
    folder = tmp_path / "objects" / doc["id"]
    blob = next(p for p in folder.iterdir() if not p.suffix)
    blob.write_bytes(b"he")

    recovered = Store(tmp_path, BASE)
    assert recovered.get(doc["id"]) == doc
    error(503, recovered.file, doc["id"], 1, "one.txt")
    assert recovered.get(other["id"]) == other
    assert recovered.file(other["id"], 1, "one.txt") == (b"hello", "text/plain")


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


def test_interrupted_publication(store, tmp_path, monkeypatch, caplog):
    first = store.create("a", "T", "M", [upload("old.txt")])
    id = first["id"]
    original = Path.write_text

    def interrupted(path, text, **kwargs):
        original(path, text[:10], **kwargs)
        raise OSError(28, "interrupted write")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", interrupted)
        with pytest.raises(OSError):
            store.update("a", id, 1, attachments=[upload("new.txt")])
    assert f"Publication failed before commit for gist {id}" in caplog.text
    assert "errno=28" in caplog.text
    assert "interrupted write" not in caplog.text
    assert store.get(id) == first
    recovered = Store(tmp_path, BASE)
    assert recovered.get(id) == first
    error(404, recovered.get, id, 2)
    assert recovered.update("a", id, 1, markdown="fixed")["revision"] == 2
    assert Store(tmp_path, BASE).get(id, 1) == first


@pytest.mark.parametrize("persisted", [True, False])
def test_uncertain_commit_blocks_retry_until_restart(
    store, tmp_path, monkeypatch, persisted, caplog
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
    assert "Uncertain commit" in caplog.text
    assert "close failed" not in caplog.text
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
        raise OSError(5, "bucket unavailable")

    with monkeypatch.context() as patch:
        if outage:
            patch.setattr("gist.store.shutil.rmtree", unavailable)
        store.delete("a", id, 2)
        if outage:
            assert id in caplog.text and "retrying on startup" in caplog.text
            assert "errno=5" in caplog.text and "bucket unavailable" not in caplog.text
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
