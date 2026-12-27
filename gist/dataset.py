"""Small, anonymous previews from the public Hub Dataset Viewer, never a file proxy."""

import json
import math
import time
from functools import lru_cache
from threading import BoundedSemaphore
from typing import Annotated
from urllib.parse import quote

import httpx
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field, field_validator

from .hub import _ID, canonical_id

Segment = Annotated[
    str, Field(min_length=1, max_length=128, pattern=r"^[^\x00-\x1f\x7f]+$")
]
_SLOTS = BoundedSemaphore(4)
_MAX_BYTES = 1024 * 1024
_MAX_COLUMNS = 8
_MAX_CELL = 256


class DatasetPage(BaseModel):
    dataset: str
    config: str
    split: str
    url: str
    offset: int
    columns: list[str]
    rows: list[dict[str, str | int | float | bool | None]]
    truncated: bool
    total: int | None = None
    nextOffset: int | None = None


class DatasetQuery(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)

    dataset: str = Field(description="hf://datasets/owner/name or owner/name")
    config: Segment | None = None
    split: Segment | None = None
    offset: int = Field(default=0, ge=0, le=2**53 - 1)
    length: int = Field(default=3, ge=1, le=10)
    columns: list[Segment] | None = Field(
        default=None, min_length=1, max_length=_MAX_COLUMNS
    )

    @field_validator("dataset")
    @classmethod
    def repo(cls, value):
        name = value.removeprefix("hf://datasets/").removeprefix("hf://dataset/")
        if not _ID.fullmatch(name) or ".." in name:
            raise ValueError(
                "Use hf://datasets/owner/name (main only, no path or revision)."
            )
        return name

    @field_validator("config", "split")
    @classmethod
    def segment(cls, value):
        if value in {".", ".."}:
            raise ValueError("Invalid Viewer path.")
        return value

    def fetch(self):
        try:
            return _fetch(
                self.dataset,
                self.config,
                self.split,
                self.offset,
                self.length,
                tuple(self.columns or ()),
                int(time.monotonic() // 300),
            )
        except (
            httpx.HTTPError,
            KeyError,
            TypeError,
            ValueError,
            AttributeError,
            RecursionError,
        ):
            raise HTTPException(
                502, "Dataset Viewer temporarily unavailable. Try again later."
            ) from None


def _load(client, endpoint, **params):
    with client.stream("GET", endpoint, params=params) as response:
        if response.status_code == 429:
            raise HTTPException(429, "Dataset Viewer rate limited. Try again later.")
        if response.status_code in {400, 401, 403, 404, 422}:
            raise HTTPException(
                404, "No public Viewer rows for this dataset/config/split."
            )
        response.raise_for_status()
        body = bytearray()
        for chunk in response.iter_bytes():
            if len(body) + len(chunk) > _MAX_BYTES:
                raise HTTPException(
                    413, "Dataset sample too large. Request fewer rows."
                )
            body.extend(chunk)
    return json.loads(body)


@lru_cache(maxsize=128)
def _fetch(repo, config, split, offset, length, columns, window):
    if not _SLOTS.acquire(blocking=False):
        raise HTTPException(429, "Too many dataset previews. Retry shortly.")
    try:
        return _sample(repo, config, split, offset, length, columns)
    finally:
        _SLOTS.release()


def _sample(repo, config, split, offset, length, columns):
    with httpx.Client(
        base_url="https://datasets-server.huggingface.co/",
        timeout=7,
        headers={"Accept-Encoding": "identity"},
        follow_redirects=False,
    ) as client:
        if "/" not in repo:
            r = client.get(
                "https://huggingface.co/api/datasets/" + repo,
                params={"expand": "private"},
            )
            repo = canonical_id(r, "dataset") or repo
        if config is None or split is None:
            pairs = _load(client, "splits", dataset=repo)["splits"]
            pair = next(
                (
                    p
                    for p in pairs
                    if (config is None or p["config"] == config)
                    and (split is None or p["split"] == split)
                ),
                None,
            )
            if not pair:
                raise HTTPException(
                    404, "No matching public config/split in the Dataset Viewer."
                )
            config, split = pair["config"], pair["split"]
        data = _load(
            client,
            "rows",
            dataset=repo,
            config=config,
            split=split,
            offset=offset,
            length=length,
        )
    names = [f["name"] for f in data["features"] if 0 < len(f["name"]) <= 128]
    if set(columns) - set(names):
        raise HTTPException(422, "Unknown column. Available: " + ", ".join(names[:20]))
    chosen = list(columns or names[:_MAX_COLUMNS])
    cut = not columns and len(chosen) < len(data["features"])
    rows = []
    for item in data["rows"][:length]:
        cells = {}
        for name in chosen:
            value = item["row"].get(name)
            if isinstance(value, (list, dict)):
                value = json.dumps(value, ensure_ascii=False, separators=(",", ":"))
            if isinstance(value, float) and not math.isfinite(value):
                value = str(value)
            if isinstance(value, str) and len(value) > _MAX_CELL:
                value = value[: _MAX_CELL - 1] + "…"
                cut = True
            cells[name] = value
        if set(item.get("truncated_cells") or ()) & set(chosen):
            cut = True
        rows.append(cells)
    total = data.get("num_rows_total")
    end = offset + len(rows)
    more = bool(rows) and (end < total if total is not None else len(rows) == length)
    url = f"https://huggingface.co/datasets/{repo}/viewer/{quote(config, safe='')}/{quote(split, safe='')}"
    return DatasetPage(
        dataset="hf://datasets/" + repo,
        config=config,
        split=split,
        url=url,
        offset=offset,
        columns=chosen,
        rows=rows,
        truncated=cut,
        total=total,
        nextOffset=end if more else None,
    )
