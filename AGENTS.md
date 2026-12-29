# hf-gist: deploy and onboard users

The GitHub repository holds the source. The running app is a **public Docker
Space** backed by a **private, writable Hub bucket**. A GitHub push does not
deploy the Space. Only deploy when asked, and confirm the destination first.

Public (default) gists are readable by anyone with the link. Signed-in and
organization visibility protect every revision and file; the author can
always read. The allowlist controls publishing, not reading. Named links are
guessable. Do not upload sensitive material or use real user data in tests.
Never roll back to a version without read checks against a bucket containing
restricted gists: older versions treat all content as public.

## 1. Prepare the deployer

Use Python 3.13 and [uv](https://docs.astral.sh/uv/). Run commands from the
repository root. The deployer needs permission to create and write a Space
and bucket in the chosen namespace. This can be a personal account or an
organization. Publishing users do **not** need those permissions.

```bash
uv sync --frozen
uv run hf auth whoami
# Only if signed out or using the wrong account, run:
# uv run hf auth login
# uv run hf auth whoami
```

Use interactive login; never put tokens in command arguments, code, chat,
logs or Git. An existing `HF_TOKEN` overrides the saved CLI login. Keep the
deployer credential on the deployer's machine, **not** in the Space.

## 2. Provision once

If the Space already exists, skip creation. Check its Settings for the
volume and allowlist before proceeding to step 3. Never point a second
Space or a development instance at a running app's bucket.

For a new deployment, replace the example values below. `PUBLISHERS` is a
comma-separated list of exact **individual HF usernames**, not emails,
display names, organization names or `@handles`. Include yourself if you
intend to publish.

```bash
export GIST_SPACE="your-namespace/hf-gist"
export BUCKET_ID="your-namespace/hf-gist-data"
export PUBLISHERS="your-username,another-username"
```

Use a fresh bucket and an unused Space ID. This creates resources on the
Hub; it intentionally stops on name collisions. If only the bucket was
created, verify its ownership and privacy before resuming at `create_repo`.

```bash
uv run python - <<'PY'
import os
from huggingface_hub import HfApi, Volume

api = HfApi()
bucket = os.environ["BUCKET_ID"]
api.create_bucket(bucket, private=True)
print(api.create_repo(
    os.environ["GIST_SPACE"],
    repo_type="space",
    space_sdk="docker",
    private=False,
    space_variables=[{"key": "GIST_ALLOWLIST", "value": os.environ["PUBLISHERS"]}],
    space_volumes=[Volume(type="bucket", source=bucket, mount_path="/data", read_only=False)],
))
PY
```

The equivalent UI setup is a public Docker Space with a private bucket
attached read-write at `/data` and `GIST_ALLOWLIST` set in Settings. Space
variables are visible to others. Use a Space secret instead if the usernames
must be hidden; do not define both a variable and a secret with the same key.

Keep **one replica, one Uvicorn worker**. Writers coordinate in process.
The bucket contains all revisions, attachments, deletion markers, reserved
slugs and view counts. Back it up as a unit; never reset it to fix a build.

## 3. Deploy or update

```bash
uv run pytest -q
uv run ruff check .
uv run ruff format --check .
git status --short
echo "$GIST_SPACE"
uv run deploy.py --space "$GIST_SPACE" "Deploy hf-gist"
```

Browser tests need Chrome or Chromium. The deployer uploads selected files
from the **working tree**, including `gist/`, not just the latest commit.
Review untracked files too. It does not provision resources or change
the allowlist. On updates, reuse the same Space and bucket.

Watch the build logs on the Space page. To find the direct app URL:

```bash
uv run python - <<'PY'
import os
from huggingface_hub import HfApi

space = HfApi().space_info(os.environ["GIST_SPACE"])
print(space.runtime.stage, space.host)
PY
```

Wait for `RUNNING`. Use the exact `https://…hf.space` host returned above,
not the `huggingface.co/spaces/…` page. If the service fails to start,
check that `/data` is mounted writable and `GIST_ALLOWLIST` is not empty.

## 4. Grant access and sign in

**Administrator:** In Space Settings, edit `GIST_ALLOWLIST` to add or remove
a username. Preserve the other names. A configuration change restarts the
Space. If using a regular variable, you can instead set the **complete** list
from the CLI login:

```bash
export PUBLISHERS="your-username,another-username"
uv run python - <<'PY'
import os
from huggingface_hub import HfApi

HfApi().add_space_variable(
    os.environ["GIST_SPACE"], key="GIST_ALLOWLIST", value=os.environ["PUBLISHERS"]
)
PY
```

**Human publisher:** Open the direct app URL in a top-level browser tab.
Choose **Sign in with Hugging Face**, authenticate with the allowlisted HF
account and approve the profile prompt. The app returns to **My gists**.
No personal access token is needed. Only the author can edit, delete or
inspect counts. Removing a user from the allowlist does not unpublish links.

Keep `hf_oauth: true`, `hf_oauth_scopes: [read-memberships]`, `sdk: docker`
and `app_port: 7860` in the README front matter. Spaces provisions OAuth
and supplies `SPACE_HOST`, `SPACE_SIGNING_SECRET`, `OAUTH_CLIENT_ID` and,
when applicable, `OAUTH_CLIENT_SECRET`. The app uses PKCE with
`openid profile read-memberships` and the
callback `https://<space-host>/login/callback`. No separate OAuth app or
repository access scope is needed on Spaces.

With a custom domain, Spaces supplies both hosts in `SPACE_HOST`, separated
by a comma. Share links and OAuth use the standard `.hf.space` host. Readers
can open either domain; sign-in moves to the standard host before setting
the state cookie. Sessions stay on that host, so an author opening the custom
domain appears signed out and may count as a reader. MCP tools accept gist
URLs on either configured host.

**Reader:** Open the shared link. Sign in if prompted; a restricted link
returns to the same gist or revision after authentication. Organization
checks use the names on the gist, not `GIST_ALLOWLIST`. Membership snapshots
expire after at most an hour (60 seconds for direct HF bearer tokens).
Sign in again or reauthorize the agent to refresh membership.

**Interactive agent:** Use the canonical `.hf.space` origin with no explicit
`Authorization` header. Public native clients can use a hosted Client ID
Metadata Document (CIMD) or dynamic registration with either device
authorization (verify the matching code) or S256 PKCE with an HTTP loopback
callback. The existing Space login handles HF identity; do not register the
agent's loopback URL with HF. CIMD needs outbound DNS and direct public HTTPS
on port 443, not new Space variables. See [README](README.md) for the document
requirements.

```bash
fast-agent go --url https://YOUR-SPACE-HOST/mcp --ptc-search
# Or sign in on connection rather than on the first protected call:
fast-agent go --url 'https://YOUR-SPACE-HOST/mcp?auth=required' --ptc-search
```

Test by asking for your gist list. Only approve an expected request. Client
names are self-reported. The CIMD host identifies the metadata source, not
the running program. Each approval permits reading accessible gists and
files, plus all owner operations including deletion for publishers.
Use **Disconnect agents** from the signed-in account menu
to revoke all your app-issued credentials. They are held by digest in memory
and last at most eight hours, not across restarts. Browser logout and upstream
HF logout do not revoke them. The HF allowlist still applies.

**Unattended agent or client without compatible OAuth:** Use a separate minimally scoped [HF user token](https://huggingface.co/settings/tokens)
for the intended user (allowlisted for publishing). No Hub write scope is needed.
Only send this token to a Space you trust: its server receives the token
and checks `whoami-v2`.
Set `HF_TOKEN` using the MCP client's secret manager or environment. For
fast-agent, replace the host below in `fast-agent.yaml`:

```yaml
mcp:
  servers:
    gist:
      target: "https://YOUR-SPACE-HOST/mcp"
      headers:
        Authorization: "Bearer ${HF_TOKEN}"
```

Use `fast-agent go --servers gist --ptc-search` with a configured model.
The `hf-gist` skill is discoverable over MCP. Try asking the agent to list
your gists without publishing. Omit `headers` entirely for anonymous reads.
Never pass tokens in prompts, tool arguments, URLs or Markdown.

**Self-hosting note:** the example in `README.md`, `scripts/smoke.py` and
the optional standalone `gist/skills/hf-gist/scripts/publish.py` target
`evalstate-hf-gist.hf.space`. The smoke script also checks for `evalstate`.
Do not run them against another account unchanged. For a different deployment,
use the MCP client configuration above and the checks below. If distributing
the standalone uploader, set its `ENDPOINT` to your trusted Space and update
the endpoint assertion in `tests/test_ptc.py` before deploying.

## 5. Verify

- Anonymous: `curl -fsS https://YOUR-SPACE-HOST/api/me` returns `{"owner":null}`.
  The login button should take you to Hugging Face, never to a local hostname.
- Signed in: open `/api/me` in the same browser. Confirm `owner` matches
  the intended HF username for a publisher, or `owner` is null and `viewer`
  matches the username for a reader. A 401 indicates missing or expired authentication;
  a 403 usually means a wrong account, missing allowlist entry or wrong owner.
- With permission to publish a test, create a disposable gist with a small
  attachment. Leave the slug blank because assigned names stay reserved.
  Open the link in a private window, verify anonymous reading and no edit
  control, then edit as the author and check both the latest and pinned links.
  Change visibility to organization members. Check the same links prompt
  for sign-in, a member can read, and an outsider gets 403. Delete only
  your test gist and verify the links return 404.
- For OAuth callback errors, retry from the direct host with cookies enabled.
  Check the README front matter and Space settings; never log secrets or
  callback codes.

## Local development

Use `GIST_ALLOWLIST=your-username uv run uvicorn gist.main:app --port 7860`
in a **separate shell without `SPACE_ID`** (that variable enables Spaces mode).
Local storage defaults to `.data/`. Local browser authentication requires
your own HF OAuth client with `http://localhost:7860/login/callback` registered
and its client settings in the environment. Automated tests use temporary
storage and mock the OAuth provider; no live HF login is required.
