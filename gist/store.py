"""Single-process store for a local directory or a mounted object bucket.

Each publication writes new blobs and a revision JSON, then creates a marker
whose *name* commits that revision. Startup indexes only marker names, so
interrupted writes without a marker are invisible. Deletion markers permanently
take precedence over all revisions and trigger cleanup on every startup.
No overwrites, atomic renames, filesystem locks, or directory mtimes required.
"""

import base64
import hashlib
import io
import json
import logging
import re
import secrets
import shutil
from collections import OrderedDict
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from fastapi import HTTPException
from PIL import Image

_log = logging.getLogger(__name__)
_FILE_LIMIT = 8 * 1024 * 1024
_TOTAL_LIMIT = 16 * 1024 * 1024
_NAME = re.compile(r"[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}")
_TYPES = {
    "png": "image/png",
    "jpg": "image/jpeg",
    "jpeg": "image/jpeg",
    "webp": "image/webp",
    "gif": "image/gif",
    "csv": "text/csv",
    "json": "application/json",
    "txt": "text/plain",
    "md": "text/markdown",
}
_DELETED = re.compile(r"([a-f0-9]{32})\.deleted")
_MARKER = re.compile(r"([a-f0-9]{64})\.([a-f0-9]{32})\.([1-9][0-9]*)\.([a-f0-9]{32})")


def _owner_key(owner: str) -> str:
    if not isinstance(owner, str) or not owner.strip():
        raise HTTPException(401, "Sign in required.")
    return hashlib.sha256(owner.encode()).hexdigest()


def _validate_text(title, markdown):
    if not isinstance(title, str) or not title.strip() or len(title) > 160:
        raise HTTPException(422, "Title must be 1–160 characters.")
    if not isinstance(markdown, str):
        raise HTTPException(422, "Markdown must be a string.")
    try:
        title.encode()
        if len(markdown.encode()) > 512 * 1024:
            raise HTTPException(413, "Markdown exceeds 512 KiB.")
    except UnicodeError:
        raise HTTPException(422, "Title and Markdown must be valid UTF-8.")


def _mime(name):
    if not isinstance(name, str) or not _NAME.fullmatch(name):
        raise HTTPException(
            422, "Use simple attachment filenames of up to 128 characters."
        )
    mime = _TYPES.get(Path(name).suffix[1:].lower())
    if not mime:
        raise HTTPException(422, "Unsupported attachment extension.")
    return mime


def _decode(name, mime, data):
    if not isinstance(data, str):
        raise HTTPException(422, f"Missing base64 data for {name}.")
    if len(data) > 4 * ((_FILE_LIMIT + 2) // 3):
        raise HTTPException(413, f"{name} exceeds 8 MiB.")
    try:
        raw = base64.b64decode(data, validate=True)
    except ValueError:
        raise HTTPException(422, f"Invalid base64 data for {name}.")
    if len(raw) > _FILE_LIMIT:
        raise HTTPException(413, f"{name} exceeds 8 MiB.")
    if mime.startswith("image/"):
        try:
            with Image.open(
                io.BytesIO(raw), formats=[mime.removeprefix("image/").upper()]
            ) as image:
                image.verify()
        except (
            OSError,
            SyntaxError,
            ValueError,
            EOFError,
            Image.DecompressionBombError,
        ):
            raise HTTPException(422, f"Invalid {mime} file: {name}.")
    else:
        try:
            raw.decode()
        except UnicodeError:
            raise HTTPException(422, f"{name} must be UTF-8 text.")
    return raw


def _prepare(previous, attachments, remove):
    """Validate the final collection (including retained files) before any I/O."""
    if not isinstance(attachments, (list, tuple)) or not isinstance(
        remove, (list, tuple)
    ):
        raise HTTPException(422, "Attachments and remove must be arrays.")
    if max(len(attachments), len(remove)) > 20:
        raise HTTPException(422, "At most 20 attachments allowed.")
    files = {f["name"]: f for f in previous}
    for name in remove:
        _mime(name)
        files.pop(name, None)
    uploads = {}
    for item in attachments:
        if not isinstance(item, dict):
            raise HTTPException(422, "Expected an attachment with name and data.")
        name = item.get("name")
        mime = _mime(name)
        if name in uploads:
            raise HTTPException(422, f"Duplicate attachment: {name}.")
        uploads[name] = (mime, item.get("data"))
        files.pop(name, None)
    if len(files) + len(uploads) > 20:
        raise HTTPException(422, "At most 20 attachments allowed.")
    size = sum(f["size"] for f in files.values())
    blobs = {}
    for name, (mime, data) in uploads.items():
        raw = _decode(name, mime, data)
        size += len(raw)
        if size > _TOTAL_LIMIT:
            raise HTTPException(413, "Attachments exceed 16 MiB in total.")
        key = secrets.token_hex(16)
        blobs[key] = raw
        files[name] = {"name": name, "mime": mime, "size": len(raw), "key": key}
    return list(files.values()), blobs


class _Cache[T]:
    """Small per-store LRU, primed on write; never hold its lock during I/O."""

    def __init__(self, limit):
        self.limit = limit
        self.items: OrderedDict[Path, T] = OrderedDict()
        self.lock = Lock()

    def get(self, path: Path) -> T | None:
        with self.lock:
            if path in self.items:
                self.items.move_to_end(path)
                return self.items[path]
            return None

    def put(self, path: Path, value: T):
        with self.lock:
            self.items[path] = value
            if len(self.items) > self.limit:
                self.items.popitem(last=False)


@dataclass
class _History:
    owner_key: str
    versions: dict[int, str] = field(default_factory=dict)
    latest: int = 0
    summary: dict | None = None
    lock: Lock = field(default_factory=Lock)


class Store:
    def __init__(self, root: Path, base_url: str):
        self.base_url = base_url.rstrip("/")
        self._objects = root / "objects"
        self._commits = root / "commits"
        self._commits.mkdir(parents=True, exist_ok=True)
        self._index: dict[str, _History] = {}
        self._index_lock = Lock()
        self._docs = _Cache[dict](64)
        self._blobs = _Cache[bytes](8)

        markers = {p.name for p in self._commits.iterdir()}
        conflicts = set()
        for name in markers:
            if match := _DELETED.fullmatch(name):
                self._cleanup(match[1])
            elif match := _MARKER.fullmatch(name):
                owner_key, id, number, key = match.groups()
                if f"{id}.deleted" in markers or id in conflicts:
                    continue
                history = self._index.setdefault(id, _History(owner_key))
                revision = int(number)
                if history.owner_key != owner_key or revision in history.versions:
                    _log.error("Conflicting commit markers; hiding gist %s", id)
                    conflicts.add(id)
                    del self._index[id]
                    continue
                history.versions[revision] = key
                history.latest = max(history.latest, revision)

    def _cleanup(self, id):
        try:
            shutil.rmtree(self._objects / id)
        except FileNotFoundError:
            pass  # Already removed; the deletion marker stays forever.
        except OSError:
            _log.exception(
                "Failed to remove objects for gist %s; retrying on startup", id
            )

    def _hide(self, id, history):
        with self._index_lock:
            self._index.pop(id, None)
        # Invalidate references already waiting for the per-gist lock.
        history.latest = 0
        history.versions.clear()

    def _commit(self, id, history, marker):
        try:
            (self._commits / marker).write_bytes(b"1")
        except OSError:
            # A failed close can still publish the marker. Don't trust a
            # possibly stale mount lookup or reuse this revision before restart.
            self._hide(id, history)
            _log.exception("Uncertain commit; hiding gist %s until restart", id)
            raise

    def _lookup(self, id):
        with self._index_lock:
            if not isinstance(id, str) or id not in self._index:
                raise HTTPException(404, "Gist not found.")
            return self._index[id]

    def _read(self, id, history, revision=None):
        if revision is None:
            revision = history.latest
        if type(revision) is not int or revision not in history.versions:
            raise HTTPException(404, "Gist or revision not found.")
        path = self._objects / id / (history.versions[revision] + ".json")
        doc = self._docs.get(path)
        if doc is None:
            doc = json.loads(path.read_bytes())
            self._docs.put(path, doc)
        return doc

    def _public(self, doc):
        url = f"{self.base_url}/g/{doc['id']}"
        files = [
            {
                "name": f["name"],
                "mime": f["mime"],
                "size": f["size"],
                "url": f"{url}/r/{doc['revision']}/files/{f['name']}",
            }
            for f in doc["attachments"]
        ]
        return {
            **doc,
            "uri": f"hf-gist://{doc['id']}",
            "url": url,
            "attachments": files,
        }

    def _publish(self, doc, history, attachments, remove):
        _validate_text(doc["title"], doc["markdown"])
        doc["attachments"], blobs = _prepare(doc["attachments"], attachments, remove)
        id, revision = doc["id"], doc["revision"]
        folder = self._objects / id
        folder.mkdir(parents=True, exist_ok=True)
        for key, raw in blobs.items():
            (folder / key).write_bytes(raw)
            self._blobs.put(folder / key, raw)

        key = secrets.token_hex(16)
        path = folder / (key + ".json")
        path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        marker = f"{history.owner_key}.{id}.{revision}.{key}"
        self._commit(id, history, marker)

        history.versions[revision] = key
        history.latest = revision
        self._docs.put(path, doc)
        history.summary = {k: v for k, v in doc.items() if k != "markdown"}
        return self._public(doc)

    def create(self, owner, title, markdown, attachments=()):
        history = _History(_owner_key(owner))
        id = secrets.token_hex(16)
        now = datetime.now(UTC).isoformat()
        doc = {
            "id": id,
            "owner": owner,
            "title": title,
            "markdown": markdown,
            "revision": 1,
            "createdAt": now,
            "updatedAt": now,
            "attachments": [],
        }
        result = self._publish(doc, history, attachments, ())
        with self._index_lock:
            self._index[id] = history
        return result

    def _authorize(self, owner, history, if_revision):
        if not history.latest:  # Deleted while waiting for the per-gist lock.
            raise HTTPException(404, "Gist not found.")
        if _owner_key(owner) != history.owner_key:
            raise HTTPException(403, "Only the owner can change this gist.")
        if type(if_revision) is not int or if_revision < 1:
            raise HTTPException(422, "Expected a positive integer revision.")
        if if_revision != history.latest:
            raise HTTPException(409, "Gist has changed. Reload before saving.")

    def update(
        self,
        owner,
        id,
        if_revision,
        title=None,
        markdown=None,
        attachments=(),
        remove=(),
    ):
        history = self._lookup(id)
        with history.lock:
            self._authorize(owner, history, if_revision)
            doc = self._read(id, history).copy()
            if title is not None:
                doc["title"] = title
            if markdown is not None:
                doc["markdown"] = markdown
            doc["revision"] += 1
            doc["updatedAt"] = datetime.now(UTC).isoformat()
            return self._publish(doc, history, attachments, remove)

    def delete(self, owner, id, if_revision):
        history = self._lookup(id)
        with history.lock:
            self._authorize(owner, history, if_revision)
            self._commit(id, history, f"{id}.deleted")
            self._hide(id, history)
        self._cleanup(id)

    def get(self, id, revision=None):
        history = self._lookup(id)
        with history.lock:
            return self._public(self._read(id, history, revision))

    def list(self, owner):
        owner_key = _owner_key(owner)
        with self._index_lock:
            entries = [
                (id, h) for id, h in self._index.items() if h.owner_key == owner_key
            ]
        results = []
        for id, history in entries:
            with history.lock:
                if not history.latest:
                    continue
                if history.summary is None:
                    doc = self._read(id, history)
                    history.summary = {k: v for k, v in doc.items() if k != "markdown"}
                results.append(self._public(history.summary))
        return sorted(results, key=lambda d: d["updatedAt"], reverse=True)

    def file(self, id, revision, name):
        history = self._lookup(id)
        with history.lock:
            doc = self._read(id, history, revision)
            for f in doc["attachments"]:
                if f["name"] == name:
                    path = self._objects / id / f["key"]
                    raw = self._blobs.get(path)
                    if raw is None:
                        raw = path.read_bytes()
                        self._blobs.put(path, raw)
                    return raw, f["mime"]
            raise HTTPException(404, "Attachment not found.")
