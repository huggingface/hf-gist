"""Approximate page views, not visitors. No identifiers, cookies, or request logs."""

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from fastapi import HTTPException

from .access import Viewer

BOT = re.compile(
    "bot|crawler|spider|preview|unfurl|slack|whatsapp|facebookexternalhit|curl/|python-|httpx/",
    re.IGNORECASE,
)


def _valid_snapshot(saved, slot):
    if not isinstance(saved, dict):
        return False
    sequence, data = saved.get("sequence"), saved.get("data")
    return (
        type(sequence) is int
        and sequence > 0
        and sequence % 2 == slot
        and isinstance(data, dict)
        and all(
            isinstance(row, dict)
            and isinstance(row.get("day"), str)
            and type(row.get("views")) is int
            and type(row.get("today")) is int
            and 0 <= row["today"] <= row["views"]
            for row in data.values()
        )
    )


class Views:
    def __init__(self, root: Path, store):
        self.store = store
        self.path = root / "metrics"
        self.path.mkdir(exist_ok=True)
        self.lock = Lock()
        self._flush_lock = Lock()
        self.dirty = False
        self.sequence = 0
        self.data = {}
        # Alternate two snapshots. Never truncate the most recent good copy.
        for slot in range(2):
            try:
                saved = json.loads((self.path / f"{slot}.json").read_text())
            except FileNotFoundError:
                continue
            except (OSError, ValueError):
                logging.getLogger(__name__).warning(
                    "Unable to read page-view snapshot %d", slot
                )
                continue
            if not _valid_snapshot(saved, slot):
                logging.getLogger(__name__).warning(
                    "Invalid page-view snapshot %d", slot
                )
                continue
            if saved["sequence"] > self.sequence:
                self.sequence = saved["sequence"]
                self.data = saved["data"]

    def flush(self):
        # Keep slot selection and writes serialized without delaying visits during I/O.
        with self._flush_lock:
            self._flush()

    def _flush(self):
        with self.lock:
            for id in list(self.data):
                if not self.store.is_active(id):
                    del self.data[id]
                    self.dirty = True
            if not self.dirty:
                return
            sequence = self.sequence + 1
            payload = json.dumps({"sequence": sequence, "data": self.data})
            self.dirty = False
        try:
            (self.path / f"{sequence % 2}.json").write_text(payload)
        except OSError:
            with self.lock:
                self.dirty = True
            logging.getLogger(__name__).exception("Unable to save page-view totals")
        else:
            self.sequence = sequence

    def visit(self, doc, viewer, headers):
        ua = headers.get("user-agent")
        if (
            viewer == doc["owner"]
            or not ua
            or BOT.search(ua)
            or any(
                token in headers.get(header, "").lower()
                for header in ("purpose", "sec-purpose")
                for token in ("prefetch", "prerender")
            )
        ):
            return
        day = datetime.now(UTC).date().isoformat()
        with self.lock:
            row = self.data.setdefault(doc["id"], {"views": 0, "today": 0, "day": day})
            row.update(
                views=row["views"] + 1,
                today=row["today"] + 1 if row["day"] == day else 1,
                day=day,
            )
            self.dirty = True

    def totals(self, id):
        with self.lock:
            row = self.data.get(id, {})
            today = datetime.now(UTC).date().isoformat()
            return {
                "views": row.get("views", 0),
                "today": row.get("today", 0) if row.get("day") == today else 0,
            }

    def stats(self, owner, id):
        if self.store.get(id, viewer=Viewer(owner))["owner"] != owner:
            raise HTTPException(403, "Only the author may view these counts.")
        return self.totals(id)
