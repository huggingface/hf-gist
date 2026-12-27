"""Run with fast-agent's Python environment and a JSON tools/list snapshot.
See README.md. This measures its BM25F ranker, not LLM accuracy.
"""

import json
import sys
from pathlib import Path

from fast_agent.ptc.search import _document, rank
from fast_agent.ptc.stubs import build_functions, render_stubs
from mcp_types import Tool

TUNING = [
    ("file", "download csv attachment"),
    ("stats", "how many views page views analytics"),
    ("get", "read shared report by url"),
    ("create", "upload image png attachment"),
    ("create", "publish Markdown benchmark results"),
    ("get", "get gist content"),
    ("file", "view attached chart image"),
    ("stats", "track views today"),
    ("list", "find all my gists"),
    ("update", "edit report"),
    ("delete", "remove the entire gist"),
    ("create", "share evaluation as a link"),
    ("update", "edit existing post"),
    ("file", "read file from gist"),
    ("list", "list reports"),
    ("dataset_rows", "sample rows from a public dataset"),
]
FOLLOW_UP = [
    ("file", "look at uploaded screenshot"),
    ("update", "change title of my gist"),
    ("get", "retrieve markdown from a link"),
    ("get", "open historical version"),
    ("list", "show my recent publications"),
    ("stats", "visitor count"),
    ("create", "put these results online"),
    ("delete", "delete my published report"),
    ("file", "read an attachment"),
    ("update", "replace csv in a post"),
    ("list", "list owned gists"),
    ("stats", "how popular is this gist"),
]


def measure(tools, queries):
    fns = build_functions(tools)
    docs = [_document(fns[t.name], t, "gist") for t in tools]
    hits = top3 = 0
    for expected, query in queries:
        matches = rank(docs, query)
        names = [
            r.document.function.tool_name.removeprefix("hf_gist_") for r in matches
        ]
        if not names or names[0] != expected:
            print(f"{query!r}: expected {expected}, ranked {names[:3]}")
        else:
            hits += 1
        top3 += expected in names[:3]
    print(f"first {hits}/{len(queries)}, top three {top3}/{len(queries)}")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Provide one or more tool snapshot JSON files.")
    for file in sys.argv[1:]:
        raw = json.loads(Path(file).read_text())
        tools = [Tool.model_validate(t) for t in raw]
        print(
            file,
            len(tools),
            "tools;",
            len(json.dumps(raw, separators=(",", ":"))),
            "JSON bytes;",
            len(render_stubs(build_functions(tools))),
            "stub chars",
        )
        print("Tuning set")
        measure(tools, TUNING)
        print("Follow-up set")
        measure(tools, FOLLOW_UP)
