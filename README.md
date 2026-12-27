---
title: hf-gist
emoji: 📝
colorFrom: yellow
colorTo: blue
sdk: docker
app_port: 7860
hf_oauth: true
short_description: Share Markdown, charts and Hub results with a link.
---

# hf-gist

[Open hf-gist](https://evalstate-hf-gist.hf.space/) · [Deploy your own Space](AGENTS.md) · Share a Markdown report with one link.

**Unlisted, not private.** No feed, directory or sign-in to read. Anyone with
the URL can read the Markdown, attachments and **all previous revisions**.
Do not share secrets. Social clients may cache previews; external HTTPS images
load from their original host. Use attachments to avoid third-party requests.

## Publish

Sign in with Hugging Face in the [direct Space](https://evalstate-hf-gist.hf.space/).
Only accounts in the publishing allowlist can create gists. Edit from your
library, paste or drop an image, or insert a chart. A `/g/ID` link always shows
the latest version. Optionally set **Permalink** when publishing or on a
later edit to get `/@username/my-report`. Slugs are 1–64 lowercase letters
or digits separated by single hyphens. They are guessable, cannot be changed
and stay reserved after deletion. The original ID link keeps working.
Click **Rev N** to pin either form with `/r/N`. Use the appearance icon in the
header to choose System, Light or Dark; this preference stays in your browser.

Only the author
can edit, delete or see approximate view counts. Deleting makes all revisions
unavailable through the app. Cached files may remain for five minutes.

## Publish from an agent

The standalone Streamable HTTP MCP server is at
`https://evalstate-hf-gist.hf.space/mcp`. For a native client supporting OAuth
with dynamic registration, S256 PKCE and a loopback callback, start with just
the URL. With a fast-agent build supporting HTTP step-up authentication:

```bash
# Start anonymously; sign in on the first owner-only tool call.
fast-agent go --url https://evalstate-hf-gist.hf.space/mcp --ptc-search

# Require authentication during connection, even before public reads.
fast-agent go --url 'https://evalstate-hf-gist.hf.space/mcp?auth=required' --ptc-search
```

Try asking it to list your gists. Follow the authorization link, sign in with
an allowlisted HF account if prompted, and review the app and callback before
choosing **Allow**. Only approve requests you initiated. The `gist` permission
includes listing, publishing, editing, deleting and viewing metrics. The agent
receives an hf-gist credential, not the HF OAuth token. Reuse is limited to
eight hours or until server restart; the client needs a working keyring for
reuse across processes. No refresh token is issued. Use the account menu →
**Disconnect agents** to revoke all your hf-gist grants. Signing out of the
browser alone does not revoke them.

**Signing in from another device (RFC 8628).** With a fast-agent build
supporting device authorization, use:

```bash
FAST_AGENT_MCP_DEVICE_CODE=1 fast-agent go --url https://evalstate-hf-gist.hf.space/mcp --ptc-search
```

Add `?auth=required` to the URL to sign in during connection. No port
forwarding or callback paste is needed. Open the verification link on your
phone (Ctrl+Y copies it in the live terminal). For the short URL,
sign in and enter the code from your terminal; the complete link skips entry.
Check that the code on the consent screen matches **your own terminal** and
that you trust the app before choosing **Allow**. Deny unexpected requests,
even if someone sends you a code or link. The request expires in five minutes.

For unattended jobs or clients without this OAuth support, configure an
explicit HF bearer token instead. Example `fast-agent.yaml`:

```yaml
mcp:
  servers:
    gist:
      target: "https://evalstate-hf-gist.hf.space/mcp"
      headers:
        Authorization: "Bearer ${HF_TOKEN}"
```

Set `HF_TOKEN` in your **client** environment using a dedicated, minimally
scoped HF token. The service only checks identity with Hub `whoami-v2`;
it doesn't need repository write permissions. Omit the header for public reads.
Never put tokens into prompts, Markdown or tool arguments.

Run `fast-agent go --servers gist --ptc-all` with a configured model.
The server advertises the **hf-gist** skill using Skills over MCP (SEP-2640)
and standard MCP resources. Read `skill://huggingface/hf-gist/SKILL.md` for
examples, the [report reference](gist/skills/hf-gist/references/report.md)
for the Markdown extensions and `scripts/publish.py` in the skill for a
direct local uploader. Example code-mode call (client prefixes may vary):

```python
post = await hf_gist_create(
    title="Validation report",
    markdown="See hf://models/Qwen/Qwen4-35B-A3B and [raw data](runs.csv).",
    attachments=[{"name": "runs.csv", "text": "run,score\\n1,0.82\\n"}],
)
print(post["url"])
```

- `hf_gist_get` and `hf_gist_file` take a bare ID, returned `hf-gist://ID`
  URI, or a full page URL (including a permalink or pinned version).
  Use `include_markdown=False` on get to inspect files without the report body.
  `hf_gist_create` and `hf_gist_update` accept an optional `slug`. `hf_gist_list` lists only your publications.
- `hf_gist_update` and `hf_gist_delete` require `if_revision`. Re-read on 409,
  reconcile the changes and retry. Uploading a same-name file replaces it in
  the new revision only.
- `hf_gist_stats` returns total and today's UTC page views. No tracking IDs,
  unique visitors or referral logs. Includes reloads; excludes recognized
  bots, signed-in author reads, prefetches, API calls and asset fetches.

## Public dataset previews

Link a dataset like `hf://datasets/lhoestq/demo1/viewer/default/train?row=1`
and choose **Preview rows** from its info card. Public samples come from the
Dataset Viewer on **main**. This is live data, not part of the gist revision.
No credentials are forwarded. Private, gated or unindexed samples may be unavailable.

```python
sample = await hf_gist_dataset_rows(
    dataset="hf://datasets/lhoestq/demo1",
    split="train",
    columns=["package_name", "star"],
    offset=1,
    length=3,
)
print(sample["rows"])
```

Omit config/split to use the first available match. Check `nextOffset` for more
and `truncated` before quoting. At most 10 rows, 8 columns, 256 characters per cell,
1 MiB upstream per response. Use a Markdown table or CSV attachment for frozen results.

## Format

GitHub-style Markdown, code highlighting, footnotes, callouts, tables,
`:::metrics`, JSON `chart` fences (line or bar), and `hf://` links. No arbitrary
HTML or scripts.

Hover or tap the info button for live public metadata on models, datasets,
Spaces, buckets, papers and collections. For example, `hf://papers/2405.02730`
and `hf://collections/owner/slug` work alongside ordinary Hub URLs. A link
like `hf://models/owner/model@refs/pr/10/README.md` opens the file on the PR;
the preview describes the repository, not that revision. Bucket links open
the browser, while embedded bucket images resolve the file directly.

Click or tap images to zoom. Reference files by name: `![Accuracy](plot.png)`.
For public Hub images, use `![Accuracy](hf://models/owner/model@revision/plot.png)`
or `![Plot](hf://datasets/owner/dataset/plot.png)`. Pin a commit to avoid drift.
Uploaded files keep their original bytes: remove sensitive metadata yourself.
New uploads with a detected EXIF GPS field, images over 25 MP, or dimensions
greater than 8192 pixels are rejected. This is not a general metadata scrubber.

Limits: 512 KiB Markdown, 160-character title, up to 20 files/16 MiB per
revision, 8 MiB each. PNG, JPEG, GIF, WebP, CSV, JSON, Markdown or plain text.

## Operations

Run **one worker and one replica**. Configure a public Docker Space with
`hf_oauth: true`, a **private** writable HF bucket mounted at `/data` and a
Space variable `GIST_ALLOWLIST` containing exact comma-separated HF usernames.
The Space supplies `SPACE_HOST`, `SPACE_SIGNING_SECRET`, `OAUTH_CLIENT_ID`
and the optional `OAUTH_CLIENT_SECRET`. No account token is required on the
Space. OAuth uses PKCE and `openid profile`; sessions last up to eight hours.
Successful Hub bearer identity checks are cached by token digest for 60 seconds.
MCP grants are checked locally against the allowlist on each protected call.
Agent OAuth requires no additional Space settings. Use the canonical Space
host for MCP discovery, not a custom-domain alias.

For device clients, discover `device_authorization_endpoint` at
`/.well-known/oauth-authorization-server`. Register a separate public client
with `client_name`, `token_endpoint_auth_method: "none"` and `grant_types:
["urn:ietf:params:oauth:grant-type:device_code"]` (no redirect URIs).
Form-POST `client_id`, `scope=gist` and `resource` (the canonical `/mcp` URL,
without query parameters) to that endpoint. Show the `user_code` and
`verification_uri`, optionally linking to `verification_uri_complete`. Keep
`device_code` secret. Form-POST it to the token endpoint with `client_id`,
the same `resource` and the device grant URN as `grant_type`. Wait `interval`
(initially two seconds) between polls on `authorization_pending`, increase
the interval by five seconds on each `slow_down`, and stop on success, expiry
or any other error. No browser callback to the client is needed.

The store writes immutable blobs, manifests and commit markers. Deletion writes
a tombstone before object cleanup; failed cleanups retry at startup. Back up
the private bucket as a unit. `gist.store` logs startup index recovery and
successful publication times in milliseconds. These measure local operations,
not confirmation that a mounted write reached remote storage.

Static asset URLs include a content fingerprint and can be cached for a year.
Markdown rendering, social cards and hot files are cached in process. View
totals flush every minute and at graceful shutdown; they are approximate after
an interruption. A sleeping Space may delay previews.

For local development use Python 3.13 and `uv sync`, then
`GIST_ALLOWLIST=yourname uv run uvicorn gist.main:app --port 7860`.
Use `http://localhost:7860` or set `GIST_URL` explicitly and set `GIST_ROOT`
to override `.data`. For browser OAuth, configure an HF OAuth client with the
matching `/login/callback` URL. Run `uv run pytest` (browser test requires
Chrome or Chromium). Tests use temporary storage and mock the OAuth provider.

To exercise OAuth with a real fast-agent CLI and Chrome locally, run
`FAST_AGENT_BIN=/absolute/path/to/fast-agent uv run pytest -q tests/test_fast_agent_oauth.py`.
The test uses the passthrough model, a disposable home and local HF identity
fixture. It does not use an HF login, model API key or deployed Space.

`uv run deploy.py --space OWNER/NAME "commit message"` uploads to the specified
existing Space. See [AGENTS.md](AGENTS.md) for provisioning, account access
and verification. `uv run scripts/smoke.py` is specific to `evalstate/hf-gist`;
it creates, reads, revises and deletes a disposable **live** test document
using the local HF login.

## Reproducing performance and search checks

`uv run -m scripts.bench_render --repeats 7` runs local Markdown stress cases.
Provide paths to Markdown files to use your own corpus. Rendering uses
markdown-it-py's inline `terminator_re` to stop at `hf://`, not every
occurrence of h. On markdown-it upgrades rerun renderer tests and the prose
benchmark. Large documents stop highlighting after 96 KiB of highlighted code;
additional blocks still render as escaped, copyable code.

For the optional search check, export the local tool definitions with
`uv run python -c 'from gist.ptc import TOOLS; import json; print(json.dumps(TOOLS))' > /tmp/gist-tools.json`.
Run `scripts/check_search.py /tmp/gist-tools.json` with the Python environment
from a fast-agent checkout. It uses that checkout's internal BM25F ranker and
reports top-1 and top-3 matches in an isolated hf-gist catalogue. It is not a
test of other tools competing in the same client or of model behaviour.
