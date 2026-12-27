"""Unauthenticated public Hub metadata. Never fetch an author-supplied URL."""

import asyncio
import re
import time
from typing import Literal

import httpx
from fastapi import HTTPException

_ID = re.compile(r"[a-zA-Z0-9_][\w.-]{0,95}(/[a-zA-Z0-9_][\w.-]{0,95})?", re.ASCII)


# Avoid downloading large repository file lists just to show a hover card.
_REPO_FIELDS = ["private", "likes", "usedStorage", "cardData", "lastModified"]
_EXPAND = {
    "model": _REPO_FIELDS
    + ["downloads", "pipeline_tag", "library_name", "safetensors"],
    "dataset": _REPO_FIELDS + ["description", "downloads"],
    "space": _REPO_FIELDS + ["sdk", "runtime"],
}


def size(n):
    for unit in ("B", "KB", "MB", "GB", "TB", "PB"):
        if n < 1000:
            return f"{n:,.3g} {unit}"
        n /= 1000
    return f"{n:.1f} EB"


def metadata(kind, id, data):
    card = data.get("cardData") or {}
    fields = {}
    if kind == "model":
        fields.update(
            Task=data.get("pipeline_tag"),
            Library=data.get("library_name"),
            Base=card.get("base_model"),
        )
        count = (data.get("safetensors") or {}).get("total")
        if count:
            fields["Parameters"] = f"{count:,}"
    elif kind == "dataset":
        fields.update(
            Tasks=card.get("task_categories"),
            Language=card.get("language"),
            Rows=card.get("size_categories"),
        )
    elif kind == "space":
        fields.update(
            SDK=data.get("sdk"), Status=(data.get("runtime") or {}).get("stage")
        )
    else:
        fields["Files"] = data.get("totalFiles")
    fields["License"] = card.get("license")
    for label, key in (("Downloads", "downloads"), ("Likes", "likes")):
        if key in data:
            fields[label] = f"{data[key]:,}"
    storage = data.get("usedStorage", data.get("size"))
    if storage is not None:
        fields["Size"] = size(storage)
    if data.get("lastModified"):
        fields["Updated"] = data["lastModified"][:10]

    def compact(value):
        if isinstance(value, list):
            value = ", ".join(map(str, value[:4]))
        return str(value)[:90]

    desc = data.get("description") or card.get("short_description") or ""
    return {
        "title": id,
        "kind": kind,
        "description": " ".join(str(desc).split())[:220],
        "fields": {
            k: compact(v) for k, v in fields.items() if v is not None and v != ""
        },
    }


def canonical_id(response, kind):
    """Return a same-kind Hub redirect target, not an arbitrary Location URL."""
    if not response.is_redirect or response.next_request is None:
        return None
    target = response.next_request.url
    prefix = f"/api/{kind}s/"
    if (
        target.scheme == "https"
        and target.host == "huggingface.co"
        and target.port is None
        and target.path.startswith(prefix)
    ):
        id = target.path[len(prefix) :]
        if _ID.fullmatch(id) and ".." not in id:
            return id
    return None


class Hub:
    def __init__(self):
        self.cache = {}
        self.active = {}
        self.client = httpx.AsyncClient(timeout=5, follow_redirects=False)

    async def close(self):
        await self.client.aclose()

    async def load(self, kind: Literal["model", "dataset", "space", "bucket"], id: str):
        if not _ID.fullmatch(id) or ".." in id:
            raise HTTPException(400, "Not a Hub resource ID.")
        key = (kind, id)
        cached = self.cache.get(key)
        if cached and cached[0] > time.monotonic():
            result = cached[1]
        else:
            # Share one request across hovering readers and bound cold fan-out.
            if key not in self.active:
                if len(self.active) >= 8:
                    raise HTTPException(429, "Preview service busy.")
                self.active[key] = asyncio.create_task(self._refresh(key))
            result = await asyncio.shield(self.active[key])
        if result is None:
            raise HTTPException(404, "No public metadata.")
        return result

    async def _refresh(self, key):
        kind, id = key
        params = {"expand": _EXPAND[kind]} if kind in _EXPAND else None
        result = None
        try:
            prefix = f"https://huggingface.co/api/{kind}s/"
            r = await self.client.get(prefix + id, params=params)
            # Legacy names (gpt2, squad) and renamed repos return a 307.
            alias = canonical_id(r, kind)
            if alias:
                r = await self.client.get(prefix + alias, params=params)
            r.raise_for_status()
            data = r.json()
            if not data.get("private"):
                result = metadata(kind, alias or id, data)
        except (httpx.HTTPError, ValueError, TypeError, AttributeError):
            pass
        finally:
            self.active.pop(key, None)
        if len(self.cache) >= 512:
            self.cache.pop(next(iter(self.cache)))
        self.cache[key] = (time.monotonic() + (600 if result else 45), result)
        return result
