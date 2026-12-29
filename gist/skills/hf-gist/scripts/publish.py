#!/usr/bin/env python3
"""Publish local Markdown and files directly to hosted HF Gist; no dependencies."""

import argparse
import base64
import json
import os
from pathlib import Path
from urllib.error import URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

ENDPOINT = "https://evalstate-hf-gist.hf.space/mcp"
MIB = 1024**2


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args):
        # Never forward the bearer token or attachments to a different location.
        return None


def read(path, limit):
    if not path.is_file():
        raise SystemExit(f"Expected a file: {path}")
    with path.open("rb") as stream:
        raw = stream.read(limit + 1)
    if len(raw) > limit:
        raise SystemExit(f"File too large: {path}")
    return raw


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--title")
    parser.add_argument("--slug", help="Optional permanent permalink name")
    parser.add_argument(
        "--visibility",
        choices=("public", "authenticated", "organization"),
        help="Access to all revisions and files (default: public on create, unchanged on update)",
    )
    parser.add_argument(
        "--organization",
        action="append",
        metavar="NAME",
        help="With --visibility organization, repeat for each HF organization (1–20)",
    )
    parser.add_argument("--markdown", type=Path, help="Path to a UTF-8 Markdown file")
    parser.add_argument(
        "--attach", action="append", type=Path, default=[], help="Repeat for each file"
    )
    parser.add_argument("--id", help="Update this ID instead of creating a new gist")
    parser.add_argument(
        "--if-revision", type=int, help="Required current revision for update"
    )
    parser.add_argument(
        "--remove", action="append", default=[], help="Drop a filename on update"
    )
    args = parser.parse_args(argv)
    params = {}
    if args.visibility == "organization":
        if not args.organization or len(args.organization) > 20:
            parser.error("Provide 1–20 --organization names")
        params["organizations"] = args.organization
    elif args.organization:
        parser.error("--organization requires --visibility organization")
    if args.visibility is not None:
        params["visibility"] = args.visibility
    if args.id is not None:
        if not args.id or not args.if_revision or args.if_revision < 1:
            parser.error("Updates require --id and a positive --if-revision")
        if not (
            args.title
            or args.slug
            or args.markdown
            or args.attach
            or args.remove
            or args.visibility
        ):
            parser.error("Supply at least one change")
        params.update(id=args.id, if_revision=args.if_revision, remove=args.remove)
    elif (
        not args.title
        or not args.markdown
        or args.remove
        or args.if_revision is not None
    ):
        parser.error(
            "Create with --title and --markdown, or update with --id and --if-revision"
        )
    if args.title is not None:
        params["title"] = args.title
    if args.slug is not None:
        params["slug"] = args.slug
    if args.markdown:
        params["markdown"] = read(args.markdown, MIB // 2).decode()
    if len(args.attach) > 20:
        parser.error("Maximum 20 files")
    files = []
    remaining = 16 * MIB
    for path in args.attach:
        raw = read(path, min(8 * MIB, remaining))
        remaining -= len(raw)
        files.append({"name": path.name, "data": base64.b64encode(raw).decode()})
    params["attachments"] = files
    return params


def main(argv=None):
    params = arguments(argv)
    token = os.environ.get("HF_TOKEN")
    if not token:
        raise SystemExit("Set HF_TOKEN in the environment")
    body = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "hf_gist_update" if "id" in params else "hf_gist_create",
            "arguments": params,
        },
    }
    request = Request(
        ENDPOINT,
        data=json.dumps(body, ensure_ascii=False).encode(),
        headers={
            "Authorization": "Bearer " + token,
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
            "MCP-Protocol-Version": "2025-11-25",
        },
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=90) as reply:
            response = json.load(reply)
    except (URLError, OSError, ValueError):
        raise SystemExit(
            "Request failed. Check your gist list before retrying."
        ) from None
    if "error" in response:
        raise SystemExit(response["error"]["message"])
    result = response["result"]
    if result.get("isError"):
        raise SystemExit(result["content"][0]["text"])
    saved = result["structuredContent"]
    keys = ("url", "uri", "id", "revision", "visibility", "organizations")
    print(json.dumps({key: saved[key] for key in keys}))


if __name__ == "__main__":
    main()
