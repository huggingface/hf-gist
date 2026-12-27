"""Page-view privacy and snapshot recovery."""

import json
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from pathlib import Path
from threading import Event
from unittest.mock import Mock

import pytest
from fastapi import HTTPException

from gist.metrics import Views

DOC = {"id": "g", "owner": "alice"}
BROWSER = {"user-agent": "Mozilla/5.0"}


@pytest.fixture
def metrics(tmp_path):
    store = Mock()
    store.get.return_value = DOC
    return Views(tmp_path, store)


def test_views_exclude_authors_bots_and_speculative_reads(metrics, monkeypatch):
    class Clock(datetime):
        current = datetime(2026, 1, 1, 23, 59, tzinfo=UTC)

        @classmethod
        def now(cls, tz):
            return cls.current.astimezone(tz)

    monkeypatch.setattr("gist.metrics.datetime", Clock)
    metrics.visit(DOC, "alice", BROWSER)
    for headers in (
        {},
        {"user-agent": "Slackbot"},
        {**BROWSER, "purpose": "PreFetch"},
        {**BROWSER, "sec-purpose": "Prerender"},
    ):
        metrics.visit(DOC, None, headers)
    assert metrics.stats("alice", "g") == {"views": 0, "today": 0}
    metrics.visit(DOC, None, {**BROWSER, "referer": "https://example.org"})
    metrics.visit(DOC, "bob", BROWSER)
    assert metrics.stats("alice", "g") == {"views": 2, "today": 2}
    with pytest.raises(HTTPException) as err:
        metrics.stats("bob", "g")
    assert err.value.status_code == 403
    metrics.flush()
    assert json.loads((metrics.path / "1.json").read_text()) == {
        "sequence": 1,
        "data": {"g": {"views": 2, "today": 2, "day": "2026-01-01"}},
    }

    Clock.current = datetime(2026, 1, 2, tzinfo=UTC)
    assert metrics.stats("alice", "g") == {"views": 2, "today": 0}
    metrics.visit(DOC, None, BROWSER)
    assert metrics.stats("alice", "g") == {"views": 3, "today": 1}


@pytest.mark.parametrize(
    "damaged",
    [
        '{"sequence": 2',
        "[]",
        '{"sequence": 2, "data": []}',
        '{"sequence": 2, "data": {"g": {"views": "2"}}}',
    ],
)
def test_invalid_newest_snapshot_falls_back(metrics, tmp_path, damaged):
    metrics.visit(DOC, None, BROWSER)
    metrics.flush()
    (metrics.path / "0.json").write_text(damaged)
    recovered = Views(tmp_path, metrics.store)
    assert recovered.totals("g")["views"] == 1
    recovered.visit(DOC, None, BROWSER)
    recovered.flush()
    assert Views(tmp_path, metrics.store).totals("g")["views"] == 2


def test_failed_write_preserves_previous_snapshot(metrics, tmp_path, monkeypatch):
    metrics.visit(DOC, None, BROWSER)
    metrics.flush()
    metrics.visit(DOC, None, BROWSER)
    write = Path.write_text

    def partial(path, data):
        write(path, data[:10])
        raise OSError("interrupted write")

    with monkeypatch.context() as patch:
        patch.setattr(Path, "write_text", partial)
        metrics.flush()
    assert Views(tmp_path, metrics.store).totals("g")["views"] == 1
    metrics.flush()
    assert Views(tmp_path, metrics.store).totals("g")["views"] == 2


def test_overlapping_flushes_use_distinct_slots(metrics, tmp_path, monkeypatch):
    first_write, second_write, release = Event(), Event(), Event()
    write = Path.write_text

    def block_first(path, data):
        if not first_write.is_set():
            first_write.set()
            assert release.wait(5), "flush did not unblock"
        else:
            second_write.set()
        return write(path, data)

    monkeypatch.setattr(Path, "write_text", block_first)
    metrics.visit(DOC, None, BROWSER)
    second_flush = Event()

    def flush_again():
        second_flush.set()
        metrics.flush()

    with ThreadPoolExecutor(max_workers=2) as executor:
        first = executor.submit(metrics.flush)
        try:
            assert first_write.wait(5)
            metrics.visit(DOC, None, BROWSER)
            second = executor.submit(flush_again)
            assert second_flush.wait(5)
            assert not second_write.wait(0.1), (
                "another flush wrote before the first finished"
            )
        finally:
            release.set()
        first.result(timeout=5)
        second.result(timeout=5)
    assert (metrics.path / "1.json").exists()
    assert (metrics.path / "0.json").exists()
    assert Views(tmp_path, metrics.store).totals("g")["views"] == 2
