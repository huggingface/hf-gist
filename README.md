---
title: hf-gist
emoji: 📝
colorFrom: yellow
colorTo: blue
sdk: docker
app_port: 7860
hf_oauth: true
hf_oauth_scopes:
  - read-memberships
short_description: Share Markdown, charts and Hub results with a link.
---

# hf-gist

[Open hf-gist](https://evalstate-hf-gist.hf.space/) · [Deploy your own Space](AGENTS.md) · Share a Markdown report with one link.

## Who can read a gist?

Choose **Visibility** in the editor. The same options work through the API and MCP.

| Visibility | Who can open a shared link |
|---|---|
| Public (default) | Anyone with the link, without signing in. Existing gists stay public. |
| Signed-in users | Anyone authenticated with Hugging Face. |
| Organization members | Signed-in members of **any** listed HF organization. |

For example, select **Organization members** and enter `huggingface` to share
with that organization. Use 1–20 comma-separated HF organization handles, not
display names or `@` prefixes. Matching is case-insensitive and by name, not ID:
review the list if an organization renames or gives up its handle.

A restricted page prompts for HF sign-in, then returns to the shared link.
Readers don't need publishing access. Authors can always read their own gists.
There is no public directory or list of gists shared with you.

**Changes affect every revision**, including pinned links, Markdown and files.
Making a gist public exposes its entire history. Restricting or deleting one
can't recall copies or cached previews. Don't share secrets. External HTTPS
images load from their original host; use attachments to avoid third-party requests.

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

Only the author can edit, delete or see approximate view counts. Deleting
makes all revisions unavailable through the app.

## Read as Markdown

Append `.md` to the **path** of any shared gist link, before any `?query` or
`#fragment`. The same visibility applies. For restricted reads a script
can send an HF bearer token in the `Authorization` header to a trusted
server (401 if missing or expired, 403 if denied). Use the ordinary link for
people and the `.md` link for a script or agent that wants the source.

| Version | Rendered page | Original Markdown |
|---|---|---|
| Latest, by ID | `/g/ID` | `/g/ID.md` |
| Pinned, by ID | `/g/ID/r/2` | `/g/ID/r/2.md` |
| Latest, by name | `/@alice/my-report` | `/@alice/my-report.md` |
| Pinned, by name | `/@alice/my-report/r/2` | `/@alice/my-report/r/2.md` |

For example, replace `ID` with the ID from a shared link:

```bash
curl -fsSL 'https://evalstate-hf-gist.hf.space/g/ID.md' -o report.md
```

The response is `text/markdown; charset=utf-8` with the original body, not
an HTML page or JSON envelope. Attachment references stay as written; the
files aren't bundled. Markdown requests don't count as page views. The
rendered page advertises its Markdown URL with `rel="alternate"`.

## Connect an MCP client

hf-gist is a standalone Streamable HTTP MCP **server**. Use your preferred
MCP client. No particular agent, model or local Python package is required.

### Choose when to sign in

| Client or use case | Endpoint | What happens |
|---|---|---|
| Public reads only | `https://evalstate-hf-gist.hf.space/mcp` | Discover tools, read a public gist or attachment, or preview public dataset rows without signing in. |
| Client supports step-up OAuth | `https://evalstate-hf-gist.hf.space/mcp` | Start anonymously. The first protected call returns an HTTP 401 Bearer challenge. The client signs you in and retries the call. |
| Client only handles OAuth at startup | `https://evalstate-hf-gist.hf.space/mcp?auth=required` | Require authentication from the first request, even for discovery and public reads on this connection. |
| Automation or no OAuth support | `https://evalstate-hf-gist.hf.space/mcp` | Supply a dedicated Hugging Face bearer token in the client's `Authorization` header. |

If a protected call fails with 401 and your client doesn't offer sign-in,
reconnect with `?auth=required`. This option requires a valid credential;
it won't force you to repeat a login if your client already has one.
Neither endpoint bypasses the publishing allowlist or ownership checks.

### Choose how to approve access

hf-gist supports two OAuth flows for public native clients. Clients can use
a hosted Client ID Metadata Document (CIMD) or dynamic registration (DCR).
The client chooses the flow independently of the endpoint above.

- **Device code:** open the approval link, or visit the verification address
  on another device and enter the short code. A prefilled link saves typing,
  not verification. Check that the code matches **your own terminal** before
  choosing **Allow**. No localhost callback is needed. Codes expire in five minutes.
- **Browser callback:** open the sign-in link and review the local callback
  address. After approval the browser returns to the client on the same
  machine (authorization code with S256 PKCE).

Sign in with your Hugging Face account. The app supplies its own
name. For CIMD, check the metadata host too. It tells you where hf-gist found
the description, not which program started the request. Reject unexpected
requests. The `gist` permission includes reading any gist or attachment
you can access. For allowlisted publishers it also includes listing
your gists, publishing, editing, deleting and viewing metrics. An approved
client receives an **hf-gist credential**, not your Hugging Face OAuth token.
It lasts up to eight hours or until the Space restarts, with no refresh token.
Each account can hold up to 32 active agent credentials; a new approval at
that limit replaces the oldest one.
Use the account menu → **Disconnect agents** to revoke your grants. Signing out
of the browser alone doesn't revoke them.

For unattended access, configure `Authorization: Bearer <HF_TOKEN>` in your
client's secret store. Unlike OAuth above, this sends a Hugging Face token to
the server. Use a dedicated, minimally scoped token. hf-gist checks identity
with Hub `whoami-v2` and needs no repository write permissions. Never put a
token in a URL, prompt, Markdown document or tool argument.

### Example client: fast-agent

[fast-agent](https://github.com/evalstate/fast-agent) is a separate MCP client.
With a build that supports step-up and device authorization, connect to
hf-gist alone or pair it with the Hugging Face Hub MCP server.

```bash
# hf-gist alone: read anonymously, then sign in for owner operations.
fast-agent --url https://evalstate-hf-gist.hf.space/mcp

# hf-gist + Hub: search for public material and publish a report.
fast-agent --url 'https://evalstate-hf-gist.hf.space/mcp,https://huggingface.co/mcp?bouquet=ptc' --ptc-search

# Alternatively, require sign-in to hf-gist during connection.
fast-agent --url 'https://evalstate-hf-gist.hf.space/mcp?auth=required'
```

The second command connects to **two independent servers**. Hub tools find
models, datasets and papers; hf-gist tools publish the report. Keep the URL
list quoted and comma-separated, with no spaces. `--ptc-search` lets the
agent look up tools as needed. Don't pass a shared `--auth` token: that flag
applies to every URL.

Try asking:

> Find three trending papers on Hugging Face. Draft a short Markdown table
> with a one-sentence summary and source link for each. Show me the draft
> before publishing it to hf-gist. After I approve, return the reader link
> and a pinned `.md` link.

To test sign-in without publishing, ask “List my gists.” In the live
terminal, open the approval link (**Ctrl+Y** copies it) or enter the short
code on another device. Drag across the code or press **Ctrl+K** to copy it.
The hyphen is optional. Confirm that the code matches before approving.
The original request resumes automatically. To prefer a browser callback,
prefix the command with `FAST_AGENT_MCP_DEVICE_CODE=0`.

![fast-agent pauses a publish request and offers a code and approval link.](docs/oauth-device.png)

<img src="docs/oauth-consent.png" width="340" alt="hf-gist shows the metadata host, matching code, account and permissions before granting access.">

*Local demonstration with a test account. Use the URL and code from your own
client, not the localhost address shown here.*

### Tools and skill

The server advertises the **hf-gist** skill using Skills over MCP (SEP-2640)
and standard MCP resources. Read `skill://huggingface/hf-gist/SKILL.md` for
examples, the [report reference](gist/skills/hf-gist/references/report.md)
for the Markdown extensions and `scripts/publish.py` in the skill for a
direct local uploader. Example code-mode call (client prefixes may vary):

```python
post = await hf_gist_create(
    title="Validation report",
    markdown="See hf://models/Qwen/Qwen4-35B-A3B and [raw data](runs.csv).",
    attachments=[{"name": "runs.csv", "text": "run,score\n1,0.82\n"}],
)
print(post["url"])
```

- `hf_gist_get` and `hf_gist_file` take a bare ID, returned `hf-gist://ID`
  URI, or a full gist URL (including named, pinned and `.md` links).
  Use `include_markdown=False` on get to inspect files without the report body.
- `hf_gist_create` and `hf_gist_update` accept an optional `slug` and the
  same access fields as `POST /api/gists` and `PATCH /api/gists/ID`:
  `visibility="public"`, `visibility="authenticated"`, or
  `visibility="organization", organizations=["huggingface", "example-team"]`.
  Omit both fields on update to keep access unchanged. Setting `visibility`
  replaces the whole policy; supply the full list for organization access.
  The returned `visibility` and `organizations` always reflect current access.
  `hf_gist_list` lists only your publications.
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
Space. OAuth uses PKCE and `openid profile read-memberships`. Keep
`read-memberships` in the Space's `hf_oauth_scopes` (or enable it on your local
OAuth app). This reads HF memberships, not repository contents.

Sessions last up to eight hours. For organization access, the server uses
[HF userinfo](https://huggingface.co/docs/hub/oauth) membership snapshots for
up to **one hour** from HF login, including for approved agents. After that,
open the link to sign in again or reauthorize the agent. Membership removals
can take that long to take effect. Browser snapshots are held in memory, not
in the cookie; restarting may prompt for sign-in sooner. HF bearer clients
use `whoami-v2` membership data cached by token digest for 60 seconds.
Missing or restricted membership does not grant organization access.
MCP grants are checked locally against the allowlist on each protected call.
Agent OAuth requires no additional Space settings. Use the canonical Space
host for MCP discovery, not a custom-domain alias.

**Client discovery.** `/.well-known/oauth-authorization-server` advertises
`client_id_metadata_document_supported: true` and `registration_endpoint`.
With [CIMD draft-03](https://datatracker.ietf.org/doc/html/draft-ietf-oauth-client-id-metadata-document-03),
use the document's exact HTTPS URL as `client_id` throughout, without calling
`/register`. One document can support both flows, for example:

```json
{
  "client_id": "https://fast-agent.ai/oauth/client-v3.json",
  "client_name": "fast-agent",
  "application_type": "native",
  "token_endpoint_auth_method": "none",
  "grant_types": ["authorization_code", "refresh_token", "urn:ietf:params:oauth:grant-type:device_code"],
  "response_types": ["code"],
  "redirect_uris": ["http://127.0.0.1/callback"]
}
```

hf-gist uses only the supported grants; it never issues refresh tokens.
Device access requires the explicit device grant. For device-only CIMD, omit
`redirect_uris` and `response_types` (an explicit empty response list is
invalid). For browser authorization, register HTTP loopback callbacks.
Only the port may vary on a loopback IP; `localhost` must match exactly.
The token request must repeat the actual redirect URI, including the port.

Use a public DNS name on port 443 and a non-root path of unreserved characters
and slashes, without dot segments, query or fragment. Serve uncompressed JSON
directly (HTTP 200, at most 5 KiB). hf-gist checks all DNS answers, connects to
a checked IP with TLS for the original host, and follows no redirects. Fetches
time out after four seconds. Valid metadata may be cached for up to five minutes.
Invalid metadata fails locally; the server does not redirect or switch to DCR.

**Device requests.** With DCR instead of CIMD, register a separate public
client with `client_name`, `token_endpoint_auth_method: "none"` and
`grant_types: ["urn:ietf:params:oauth:grant-type:device_code"]` (no redirect
URIs). With either method, form-POST `client_id`, `scope=gist` and `resource`
(the canonical `/mcp` URL, without query parameters) to the advertised
`device_authorization_endpoint`. Show the `user_code` and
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
