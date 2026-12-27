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

[Open hf-gist](https://evalstate-hf-gist.hf.space/) · Share a Markdown report with one link.

**Unlisted, not private.** No feed, directory or sign-in to read. Anyone with
the URL can read the Markdown, attachments and **all previous revisions**.
Do not share secrets. Social clients may cache previews; external HTTPS images
load from their original host. Use attachments to avoid third-party requests.

## Publish

Sign in with Hugging Face in the [direct Space](https://evalstate-hf-gist.hf.space/).
Only accounts in the publishing allowlist can create gists. Edit from your
library, paste or drop an image, or insert a chart. A `/g/ID` link always shows
the latest version. Click **Rev N** to pin a `/g/ID/r/N` link. Only the author
can edit, delete or see approximate view counts. Deleting makes all revisions
unavailable through the app. Cached files may remain for five minutes.

## Publish from an agent

The standalone Streamable HTTP MCP server is at
`https://evalstate-hf-gist.hf.space/mcp`. Example `fast-agent.yaml`:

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

- `hf_gist_get` and `hf_gist_file` take a bare ID or returned `hf-gist://ID`
  URI. `hf_gist_list` lists only your publications.
- `hf_gist_update` and `hf_gist_delete` require `if_revision`. Re-read on 409,
  reconcile the changes and retry. Uploading a same-name file replaces it in
  the new revision only.
- `hf_gist_stats` returns total and today's UTC page views. No tracking IDs,
  unique visitors or referral logs. Includes reloads; excludes recognized
  bots, signed-in author reads, prefetches, API calls and asset fetches.

## Format

GitHub-style Markdown, code highlighting, footnotes, callouts, tables,
`:::metrics`, JSON `chart` fences (line or bar), and `hf://` links. Hub
metadata is public-only, loaded on hover or tap. No arbitrary HTML or scripts.
Click or tap images to zoom. Reference files by name: `![Accuracy](plot.png)`.

Limits: 512 KiB Markdown, 160-character title, up to 20 files/16 MiB per
revision, 8 MiB each. PNG, JPEG, GIF, WebP, CSV, JSON, Markdown or plain text.

## Operations

Run **one worker and one replica**. Configure a public Docker Space with
`hf_oauth: true`, a **private** writable HF bucket mounted at `/data` and a
Space variable `GIST_ALLOWLIST` containing exact comma-separated HF usernames.
The Space supplies `SPACE_HOST`, `SPACE_SIGNING_SECRET`, `OAUTH_CLIENT_ID`
and the optional `OAUTH_CLIENT_SECRET`. No account token is required on the
Space. OAuth uses PKCE and `openid profile`; sessions last up to eight hours.
Successful bearer identity checks are cached by token digest for 60 seconds.

The store writes immutable blobs, manifests and commit markers. Deletion writes
a tombstone before object cleanup; failed cleanups retry at startup. Back up
the private bucket as a unit. Markdown rendering, social cards and hot files
are cached in process. View totals flush every minute and at graceful shutdown;
they are approximate after an interruption. A sleeping Space may delay previews.

For local development use Python 3.13 and `uv sync`, then
`GIST_ALLOWLIST=yourname uv run uvicorn gist.main:app --port 7860`.
Use `http://localhost:7860` or set `GIST_URL` explicitly and set `GIST_ROOT`
to override `.data`. For browser OAuth, configure an HF OAuth client with the
matching `/login/callback` URL. Run `uv run pytest` (browser test requires
Chrome or Chromium). Tests use temporary storage and mock the OAuth provider.

`uv run deploy.py "commit message"` publishes the application to
`evalstate/hf-gist`. `uv run scripts/smoke.py` creates, reads, revises and
deletes one disposable **live** test document using the local HF login.
