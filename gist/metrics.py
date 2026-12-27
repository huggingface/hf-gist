"""Approximate page views, not visitors. No identifiers, cookies, or request logs."""

import json
import logging
import re
from datetime import UTC, datetime
from pathlib import Path
from threading import Lock

from fastapi import HTTPException

BOT = re.compile(
    "bot|crawler|spider|preview|unfurl|slack|whatsapp|facebookexternalhit|curl/|python-|httpx/",
    re.IGNORECASE,
)


class Views:
    def __init__(self, root: Path, store):
        self.store = store
        self.path = root / "metrics"
        self.path.mkdir(exist_ok=True)
        self.lock = Lock()
        self.dirty = False
        self.sequence = 0
        self.data = {}
        # Alternate two snapshots. Never truncate the most recent good copy.
        for slot in range(2):
            try:
                saved = json.loads((self.path / f"{slot}.json").read_text())
            except (FileNotFoundError, ValueError):
                continue
            if saved["sequence"] > self.sequence:
                self.sequence = saved["sequence"]
                self.data = saved["data"]

    def flush(self):
        with self.lock:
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
            or "prefetch"
            in (headers.get("purpose", "") + headers.get("sec-purpose", ""))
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
        if self.store.get(id)["owner"] != owner:
            raise HTTPException(403, "Only the author may view these counts.")
        return self.totals(id)
