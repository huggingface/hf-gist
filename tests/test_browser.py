"""Local browser path including paste-like upload, preview, publish, read, edit.
Uses an isolated local server, with OAuth mocked at the provider boundary.
"""

import re
import shutil
import socket
import time
from io import BytesIO
from threading import Thread
from unittest.mock import AsyncMock

import pytest
import uvicorn
from PIL import Image
from playwright.sync_api import expect, sync_playwright

from gist.web import create_app


@pytest.fixture
def site(tmp_path, monkeypatch):
    monkeypatch.setenv("GIST_ALLOWLIST", "alice")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        base = f"http://127.0.0.1:{sock.getsockname()[1]}"
        app = create_app(tmp_path, base)
        hf = app.state.auth.hf
        hf.authorize_access_token = AsyncMock(return_value={"access_token": "opaque"})
        hf.userinfo = AsyncMock(return_value={"preferred_username": "alice"})
        server = uvicorn.Server(uvicorn.Config(app, log_level="error", ws="none"))
        thread = Thread(target=server.run, kwargs={"sockets": [sock]}, daemon=True)
        thread.start()
        try:
            for _ in range(100):
                if server.started:
                    break
                time.sleep(0.05)
            assert server.started
            yield base
        finally:
            server.should_exit = True
            thread.join(10)


def fits(page):
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_post_and_share(site):
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Requires Chrome or Chromium")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome)
        page = browser.new_page(viewport={"width": 1280, "height": 850})
        page.set_default_timeout(5000)
        errors = []
        page.on("pageerror", lambda e: errors.append(str(e)))
        page.goto(site)
        fits(page)
        page.click('[data-panel="source"]')
        expect(page.locator("#source")).to_contain_text(":::metrics")
        page.goto(site + "/login/callback?code=test")
        page.click('main a[href="/new"]')
        page.fill("#title", "Batch size experiment")
        page.fill(
            "#markdown",
            "We compared **two** configurations. [Model](https://huggingface.co/openai-community/gpt2)\n\n",
        )
        page.click("#metrics")
        page.click("#chart")
        png = BytesIO()
        Image.new("RGB", (1250, 410), "gold").save(png, "PNG")
        page.set_input_files(
            "#files",
            {"name": "figure.png", "mimeType": "image/png", "buffer": png.getvalue()},
        )
        page.click('[data-panel="preview"]')
        expect(page.locator("#preview img")).to_be_visible()
        page.click("#publish")
        page.wait_for_url(re.compile(site + "/g/[a-z0-9]+$"))
        link = page.url
        expect(page.locator("article h1")).to_have_text("Batch size experiment")
        page.click("article a[href$='/edit']")
        page.fill("#title", "Revised trial")
        page.click("#publish")
        page.wait_for_url(link)
        expect(page.locator("article h1")).to_have_text("Revised trial")
        fits(page)
        mobile = browser.new_page(
            viewport={"width": 360, "height": 780},
            is_mobile=True,
            has_touch=True,
            color_scheme="dark",
        )
        mobile.set_default_timeout(5000)
        mobile.on("pageerror", lambda e: errors.append(str(e)))
        mobile.route(
            "**/api/hub?*",
            lambda route: route.fulfill(json={"fields": {"Downloads": "1,000"}}),
        )
        mobile.goto(site)
        fits(mobile)
        mobile.goto(link)
        fits(mobile)
        expect(mobile.locator("article a[href$='/edit']")).to_have_count(0)
        mobile.tap(".hub-info")
        expect(mobile.locator(".hub-card")).to_contain_text("1,000")
        mobile.tap(".hub-card button")
        mobile.tap(".prose img")
        expect(mobile.locator("#viewer")).to_be_visible()
        mobile.tap("[data-scale='1']")
        mobile.tap("#viewer [data-close]")
        mobile.goto(link + "/r/1")
        expect(mobile.locator("article h1")).to_have_text("Batch size experiment")
        assert not errors
        browser.close()
