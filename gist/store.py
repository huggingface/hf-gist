"""Single-process store for a local directory or a mounted object bucket.

Each publication writes new blobs and a revision JSON, then creates a marker
whose *name* commits that revision. Startup indexes only marker names, so
interrupted writes without a marker are invisible. Deletion markers permanently
take precedence over all revisions and trigger cleanup on every startup.
Slug claims are part of publication markers and survive deletion.
No overwrites, atomic renames, filesystem locks, or directory mtimes required.
"""

import base64
import hashlib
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
from time import perf_counter

from fastapi import HTTPException

from .access import Viewer, normalize_access, require_access
from .images import validate_image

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
_BLOB_KEY = re.compile(r"[a-f0-9]{32}")
_DELETED = re.compile(r"([a-f0-9]{32})\.deleted")
_SLUG = re.compile(r"(?=[a-z0-9-]{1,64}\Z)[a-z0-9]+(?:-[a-z0-9]+)*")
_MARKER = re.compile(
    rf"([a-f0-9]{{64}})\.([a-f0-9]{{32}})\.([1-9][0-9]*)\.([a-f0-9]{{32}})"
    rf"(?:\.({_SLUG.pattern}))?"
)


def _owner_key(owner: str) -> str:
    if not isinstance(owner, str) or not owner.strip():
        raise HTTPException(401, "Sign in required.")
    return hashlib.sha256(owner.encode()).hexdigest()


def _valid_slug(slug):
    return isinstance(slug, str) and _SLUG.fullmatch(slug) is not None


def _validate_slug(slug):
    if slug is not None and not _valid_slug(slug):
        raise HTTPException(
            422,
            "Slug must be 1–64 lowercase letters or digits, with single hyphens between words.",
        )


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
        validate_image(raw, mime, name)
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


def _set_access(doc, visibility, organizations):
    if visibility is None:
        # Some clients fill in an empty list for omitted optional arrays.
        if organizations is not None and organizations != []:
            raise HTTPException(422, "Organizations require visibility.")
        return
    doc["visibility"], doc["organizations"] = normalize_access(
        visibility, organizations
    )


def _validate_manifest(doc, id, revision, owner_key, slug):
    """Keep disk metadata bound to its commit, including safe attachment paths."""
    if (
        not isinstance(doc, dict)
        or doc.get("id") != id
        or type(doc.get("revision")) is not int
        or doc["revision"] != revision
        or _owner_key(doc.get("owner")) != owner_key
        or doc.get("slug") != slug
        or not all(
            isinstance(doc.get(key), str)
            for key in ("title", "markdown", "createdAt", "updatedAt")
        )
        or not isinstance(doc.get("attachments"), list)
    ):
        raise ValueError("Invalid revision manifest")
    # Only pre-policy manifests omit both fields. Never default a partial
    # or malformed policy to public, even when reading a pinned revision.
    if "visibility" not in doc and "organizations" not in doc:
        doc.update(visibility="public", organizations=[])
    elif not isinstance(doc.get("organizations"), list):
        raise ValueError("Invalid organization list")
    else:
        doc["visibility"], doc["organizations"] = normalize_access(
            doc.get("visibility"), doc["organizations"]
        )
    for file in doc["attachments"]:
        if (
            not isinstance(file, dict)
            or not isinstance(file.get("key"), str)
            or not _BLOB_KEY.fullmatch(file["key"])
            or type(file.get("size")) is not int
            or not 0 <= file["size"] <= _FILE_LIMIT
            or _mime(file.get("name")) != file.get("mime")
        ):
            raise ValueError("Invalid attachment metadata")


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

    def remove_folder(self, folder: Path):
        with self.lock:
            for path in [path for path in self.items if path.parent == folder]:
                del self.items[path]


@dataclass
class _History:
    owner_key: str
    versions: dict[int, tuple[str, str | None]] = field(default_factory=dict)
    latest: int = 0
    summary: dict | None = None
    lock: Lock = field(default_factory=Lock)


class Store:
    def __init__(self, root: Path, base_url: str, *, aliases: tuple[str, ...] = ()):
        started = perf_counter()
        self.base_url = base_url.rstrip("/")
        self.origins = (self.base_url, *aliases)
        self._objects = root / "objects"
        self._commits = root / "commits"
        self._commits.mkdir(parents=True, exist_ok=True)
        self._index: dict[str, _History] = {}
        # Includes deleted and uncertain publications. None denotes a conflict.
        self._slugs: dict[tuple[str, str], str | None] = {}
        self._index_lock = Lock()
        self._docs = _Cache[dict](64)
        self._blobs = _Cache[bytes](8)

        markers = {p.name for p in self._commits.iterdir()}
        conflicts = set()
        for name in markers:
            if match := _DELETED.fullmatch(name):
                self._cleanup(match[1])
            elif match := _MARKER.fullmatch(name):
                owner_key, id, number, key, slug = match.groups()
                if slug is not None:
                    claim = owner_key, slug
                    if self._slugs.setdefault(claim, id) not in (id, None):
                        _log.error("Conflicting slug commit markers for gist %s", id)
                        self._slugs[claim] = None
                if f"{id}.deleted" in markers or id in conflicts:
                    continue
                history = self._index.setdefault(id, _History(owner_key))
                revision = int(number)
                if history.owner_key != owner_key or revision in history.versions:
                    _log.error("Conflicting commit markers; hiding gist %s", id)
                    conflicts.add(id)
                    del self._index[id]
                    continue
                history.versions[revision] = key, slug
                history.latest = max(history.latest, revision)
        _log.info(
            "Index recovery: entries=%d active=%d duration_ms=%.2f",
            len(markers),
            len(self._index),
            (perf_counter() - started) * 1000,
        )

    def _cleanup(self, id):
        try:
            shutil.rmtree(self._objects / id)
        except FileNotFoundError:
            pass  # Already removed; the deletion marker stays forever.
        except OSError as exc:
            _log.error(
                "Failed to remove objects for gist %s; retrying on startup (errno=%s)",
                id,
                exc.errno,
            )

    def _hide(self, id, history):
        with self._index_lock:
            self._index.pop(id, None)
        # Invalidate references already waiting for the per-gist lock.
        history.latest = 0
        history.versions.clear()
        folder = self._objects / id
        self._docs.remove_folder(folder)
        self._blobs.remove_folder(folder)

    def _commit(self, id, history, marker):
        try:
            (self._commits / marker).write_bytes(b"1")
        except OSError as exc:
            # A failed close can still publish the marker. Don't trust a
            # possibly stale mount lookup or reuse this revision before restart.
            self._hide(id, history)
            _log.error(
                "Uncertain commit; hiding gist %s until restart (errno=%s)",
                id,
                exc.errno,
            )
            raise

    def is_active(self, id):
        with self._index_lock:
            return id in self._index

    def _lookup(self, id):
        with self._index_lock:
            if not isinstance(id, str) or id not in self._index:
                raise HTTPException(404, "Gist not found.")
            return self._index[id]

    def resolve(self, owner, slug) -> str:
        if _valid_slug(slug):
            try:
                owner_key = _owner_key(owner)
            except (HTTPException, UnicodeError):
                raise HTTPException(404, "Gist not found.") from None
            with self._index_lock:
                id = self._slugs.get((owner_key, slug))
                history = self._index.get(id) if id is not None else None
            if id is not None and history is not None:
                with history.lock:
                    # A pending claim on an existing gist is not yet public.
                    if history.latest and history.versions[history.latest][1] == slug:
                        return id
        raise HTTPException(404, "Gist not found.")

    def _read(self, id, history, revision=None):
        if revision is None:
            revision = history.latest
        if type(revision) is not int or revision not in history.versions:
            raise HTTPException(404, "Gist or revision not found.")
        key, slug = history.versions[revision]
        path = self._objects / id / (key + ".json")
        doc = self._docs.get(path)
        if doc is None:
            try:
                doc = json.loads(path.read_bytes())
                _validate_manifest(doc, id, revision, history.owner_key, slug)
            except (OSError, ValueError, HTTPException):
                _log.error(
                    "Unable to read manifest for gist %s revision %d", id, revision
                )
                raise HTTPException(
                    503, "Gist data is temporarily unavailable."
                ) from None
            self._docs.put(path, doc)
        return doc

    def _read_visible(self, id, history, revision, viewer):
        # Hold the per-gist lock across authorization and the pinned read.
        latest = self._read(id, history)
        require_access(latest, viewer)
        if revision is None:
            return latest
        doc = self._read(id, history, revision)
        # Links and access belong to the gist, not the revision's content.
        return {
            **doc,
            "slug": latest.get("slug"),
            "visibility": latest["visibility"],
            "organizations": latest["organizations"],
        }

    def _public(self, doc):
        slug = doc.get("slug")
        id_url = f"{self.base_url}/g/{doc['id']}"
        files = [
            {
                "name": f["name"],
                "mime": f["mime"],
                "size": f["size"],
                "url": f"{id_url}/r/{doc['revision']}/files/{f['name']}",
            }
            for f in doc["attachments"]
        ]
        return {
            **doc,
            "uri": f"hf-gist://{doc['id']}",
            "slug": slug,
            "organizations": doc["organizations"].copy(),
            "url": f"{self.base_url}/@{doc['owner']}/{slug}" if slug else id_url,
            "attachments": files,
        }

    def _publish(self, doc, history, attachments, remove):
        started = perf_counter()
        _validate_text(doc["title"], doc["markdown"])
        doc["attachments"], blobs = _prepare(doc["attachments"], attachments, remove)
        id, revision = doc["id"], doc["revision"]
        slug = doc.get("slug")
        key = secrets.token_hex(16)
        marker = f"{history.owner_key}.{id}.{revision}.{key}"
        if slug is not None:
            marker += f".{slug}"
        if len(marker) > 255:
            raise HTTPException(503, "Gist revision limit reached.")

        claim = None
        if slug is not None:
            alias = history.owner_key, slug
            with self._index_lock:
                if alias not in self._slugs:
                    self._slugs[alias] = id
                    claim = alias
                elif self._slugs[alias] != id:
                    raise HTTPException(409, "This slug is already in use.")

        folder = self._objects / id
        path = folder / (key + ".json")
        try:
            folder.mkdir(parents=True, exist_ok=True)
            for blob_key, raw in blobs.items():
                (folder / blob_key).write_bytes(raw)
                self._blobs.put(folder / blob_key, raw)
            path.write_text(json.dumps(doc, ensure_ascii=False), encoding="utf-8")
        except Exception as exc:
            # No marker write was attempted, so a new claim can be released.
            if claim is not None:
                with self._index_lock:
                    del self._slugs[claim]
            _log.error(
                "Publication failed before commit for gist %s: %s (errno=%s)",
                id,
                type(exc).__name__,
                getattr(exc, "errno", None),
            )
            raise

        # If publication is uncertain, _commit hides the gist but keeps its claim.
        self._commit(id, history, marker)
        history.versions[revision] = key, slug
        history.latest = revision
        self._docs.put(path, doc)
        history.summary = {k: v for k, v in doc.items() if k != "markdown"}
        _log.info(
            "Publication: revision=%d uploads=%d duration_ms=%.2f",
            revision,
            len(blobs),
            (perf_counter() - started) * 1000,
        )
        return self._public(doc)

    def create(
        self,
        owner,
        title,
        markdown,
        attachments=(),
        *,
        slug=None,
        visibility=None,
        organizations=None,
    ):
        history = _History(_owner_key(owner))
        _validate_slug(slug)
        id = secrets.token_hex(16)
        now = datetime.now(UTC).isoformat()
        doc = {
            "id": id,
            "owner": owner,
            "slug": slug,
            "visibility": "public",
            "organizations": [],
            "title": title,
            "markdown": markdown,
            "revision": 1,
            "createdAt": now,
            "updatedAt": now,
            "attachments": [],
        }
        _set_access(doc, visibility, organizations)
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
        *,
        slug=None,
        visibility=None,
        organizations=None,
    ):
        history = self._lookup(id)
        with history.lock:
            self._authorize(owner, history, if_revision)
            doc = self._read(id, history).copy()
            _set_access(doc, visibility, organizations)
            if slug is not None:
                _validate_slug(slug)
                if doc.get("slug") not in (None, slug):
                    raise HTTPException(409, "A gist's slug cannot be changed.")
                doc["slug"] = slug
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

    def get(self, id, revision=None, *, viewer: Viewer | None = None):
        history = self._lookup(id)
        with history.lock:
            return self._public(self._read_visible(id, history, revision, viewer))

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
                    try:
                        doc = self._read(id, history)
                    except HTTPException as exc:
                        if exc.status_code != 503:
                            raise
                        continue  # A damaged gist must not hide the rest of the library.
                    history.summary = {k: v for k, v in doc.items() if k != "markdown"}
                results.append(self._public(history.summary))
        return sorted(results, key=lambda d: d["updatedAt"], reverse=True)

    def file(self, id, revision, name, *, viewer: Viewer | None = None):
        history = self._lookup(id)
        with history.lock:
            doc = self._read_visible(id, history, revision, viewer)
            for f in doc["attachments"]:
                if f["name"] == name:
                    path = self._objects / id / f["key"]
                    raw = self._blobs.get(path)
                    if raw is None:
                        try:
                            raw = path.read_bytes()
                            if len(raw) != f["size"]:
                                raise ValueError("Unexpected attachment size")
                        except (OSError, ValueError):
                            _log.error("Unable to read attachment for gist %s", id)
                            raise HTTPException(
                                503, "Attachment is temporarily unavailable."
                            ) from None
                        self._blobs.put(path, raw)
                    return raw, f["mime"]
            raise HTTPException(404, "Attachment not found.")
