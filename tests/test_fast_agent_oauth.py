"""Optional real fast-agent CLI + Chrome round trip, no account or model required.

FAST_AGENT_BIN=/path/to/fast-agent uv run pytest -q tests/test_fast_agent_oauth.py
"""

import asyncio
import json
import os
import re
import shutil
import socket
from urllib.parse import urlencode, urlsplit

import pytest
import uvicorn
from fastapi import Request
from fastapi.responses import RedirectResponse
from playwright.async_api import async_playwright

from gist.web import create_app

CLI = os.getenv("FAST_AGENT_BIN")
CHROME = shutil.which("google-chrome") or shutil.which("chromium")


def simulate_hub(app, origin):
    """Simulate the upstream identity provider. Authlib still performs the exchange."""
    provider = origin.replace("localhost", "127.0.0.1") + "/hf"
    app.state.auth.hf.server_metadata.update(
        authorization_endpoint=provider + "/authorize",
        token_endpoint=provider + "/token",
        userinfo_endpoint=provider + "/userinfo",
        _loaded_at=1,
    )

    @app.get("/hf/authorize")
    async def authorize(state: str, redirect_uri: str, code_challenge_method: str):
        assert code_challenge_method == "S256"
        assert redirect_uri == origin + "/login/callback"
        return RedirectResponse(
            redirect_uri + "?" + urlencode({"code": "test", "state": state})
        )

    @app.post("/hf/token")
    async def token(request: Request):
        assert (await request.form())["code"] == "test"
        return {"access_token": "upstream-only", "token_type": "Bearer"}

    @app.get("/hf/userinfo")
    async def profile(request: Request):
        assert request.headers["authorization"] == "Bearer upstream-only"
        return {"sub": "fixture", "preferred_username": "alice"}


async def approve(url, code=None):
    async with async_playwright() as pw:
        browser = await pw.chromium.launch(executable_path=CHROME)
        page = await browser.new_page()
        page.set_default_timeout(5000)
        await page.route(
            "**/*",
            lambda r: (
                r.continue_()
                if urlsplit(r.request.url).hostname in ("127.0.0.1", "localhost")
                else r.abort()
            ),
        )
        await page.goto(url)
        if code:
            await page.fill("input[name=user_code]", code)
            await page.click('button[type="submit"]:visible')
            assert code in await page.inner_text("#user-code")
        assert "fast-agent" in await page.inner_text("main")
        await page.click('button[value="allow"]')
        if code:
            assert "Agent connected" in await page.inner_text("main")
        else:
            await page.wait_for_url("**/callback?*")
        await browser.close()


@pytest.mark.skipif(
    not CLI or not CHROME, reason="Set FAST_AGENT_BIN and install Chrome"
)
@pytest.mark.parametrize("required", [False, True])
@pytest.mark.parametrize("device", [False, True])
@pytest.mark.parametrize("cimd", [False, True], ids=["dcr", "cimd"])
async def test_cli_oauth(tmp_path, monkeypatch, required, device, cimd):
    monkeypatch.delenv("SPACE_ID", raising=False)
    monkeypatch.delenv("OAUTH_CLIENT_SECRET", raising=False)
    monkeypatch.setenv("GIST_ALLOWLIST", "alice")
    monkeypatch.setenv("OAUTH_CLIENT_ID", "fixture")
    monkeypatch.setenv("SPACE_SIGNING_SECRET", "test-only")
    document = "https://native.example/oauth/client.json"
    fetched = []

    async def fetch_metadata(client_id):
        fetched.append(client_id)
        return {
            "client_id": document,
            "client_name": "fast-agent",
            "application_type": "native",
            "redirect_uris": ["http://127.0.0.1/callback"],
            "grant_types": [
                "authorization_code",
                "refresh_token",
                "urn:ietf:params:oauth:grant-type:device_code",
            ],
            "response_types": ["code"],
            "token_endpoint_auth_method": "none",
        }, 300

    monkeypatch.setattr("gist.cimd.fetch_metadata", fetch_metadata)
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
        origin = f"http://localhost:{port}"
        app = create_app(tmp_path / "data", origin)
        simulate_hub(app, origin)
        calls = []
        registrations = []

        @app.middleware("http")
        async def observe(request, call_next):
            if request.url.path == "/register":
                registrations.append(await request.json())
            if request.url.path != "/mcp":
                return await call_next(request)
            body = await request.json()
            method = body.get("params", {}).get("name", body["method"])
            response = await call_next(request)
            calls.append((method, response.status_code))
            return response

        server = uvicorn.Server(
            uvicorn.Config(app, access_log=False, log_level="error", ws="none")
        )
        task = asyncio.create_task(server.serve(sockets=[sock]))
        try:
            async with asyncio.timeout(40):
                while not server.started:
                    if task.done():
                        await task
                        pytest.fail("Local server did not start")
                    await asyncio.sleep(0.05)
                await run_cli(
                    tmp_path, origin, port, required, device, document if cimd else ""
                )
        finally:
            server.should_exit = True
            await task
    assert fetched == ([document] if cimd else [])
    assert len(registrations) == (0 if cimd else 1)
    assert calls[0] == ("server/discover", 401 if required else 200)
    assert [s for name, s in calls if name == "hf_gist_create"] == (
        [200] if required else [401, 200]
    )
    assert [s for name, s in calls if name == "hf_gist_list"] == [200]
    assert len(list((tmp_path / "data" / "commits").iterdir())) == 1


async def run_cli(home, origin, port, required, device, document):
    prefix = f"localhost_{port}_mcp__hf_gist_"
    code = (
        f"post = await {prefix}create(title='Test', markdown='Hello')\n"
        f"print(await {prefix}list())"
    )
    url = origin + "/mcp" + ("?auth=required" if required else "")
    cli = await asyncio.create_subprocess_exec(
        CLI,
        "--no-update-check",
        "go",
        "--url",
        url,
        "--model",
        "passthrough",
        "--ptc-all",
        "--message",
        "***CALL_TOOL exec_sandbox " + json.dumps({"code": code}),
        cwd=home,
        env={
            "PATH": os.environ["PATH"],
            "HOME": str(home),
            "FAST_AGENT_OAUTH_CLIENT_METADATA_URL": document,
            **({} if device else {"FAST_AGENT_MCP_DEVICE_CODE": "0"}),
            "COLUMNS": "3000",
            "NO_COLOR": "1",
            "TERM": "dumb",
            "PYTHONUNBUFFERED": "1",
            "PYTHON_KEYRING_BACKEND": "keyring.backends.fail.Keyring",
        },
        stdout=asyncio.subprocess.PIPE,
        stderr=asyncio.subprocess.STDOUT,
        stdin=asyncio.subprocess.DEVNULL,
    )
    prompts = 0
    try:
        while line := await cli.stdout.readline():
            if device:
                code = re.search(
                    re.escape(origin)
                    + r"/oauth/device and enter code ([A-Z]{4}-[A-Z]{4})",
                    line.decode(errors="replace"),
                )
                if code:
                    prompts += 1
                    await approve(origin + "/oauth/device", code[1])
                continue
            link = re.search(
                re.escape(origin) + r"/authorize\?[^\s\x1b]+",
                line.decode(errors="replace"),
            )
            if link:
                prompts += 1
                await approve(link[0])
        assert await cli.wait() == 0
        assert prompts == 1
    finally:
        if cli.returncode is None:
            cli.kill()
            await cli.wait()
