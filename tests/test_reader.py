import shutil

import pytest
from playwright.sync_api import expect, sync_playwright


@pytest.fixture
def browser():
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Requires Chrome or Chromium")
    with sync_playwright() as pw:
        b = pw.chromium.launch(executable_path=chrome)
        yield b
        b.close()


def test_system_override_and_mobile(site, browser):
    page = browser.new_page(viewport={"width": 320, "height": 720}, color_scheme="dark")
    page.goto(site)

    def background():
        return page.evaluate("getComputedStyle(document.body).backgroundColor")

    dark = background()
    page.emulate_media(color_scheme="light")
    assert dark != background()
    page.select_option("#theme", "dark")
    assert background() == dark
    page.reload()
    assert background() == dark and page.input_value("#theme") == "dark"
    page.select_option("#theme", "light")
    page.emulate_media(color_scheme="dark")
    assert background() != dark
    page.select_option("#theme", "system")
    assert background() == dark
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.goto(site + "/login/callback?code=test")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")


def test_interactive_dataset_preview(site, browser):
    page = browser.new_page(
        viewport={"width": 360, "height": 780}, is_mobile=True, has_touch=True
    )
    page.set_default_timeout(4000)
    page.goto(site + "/login/callback?code=test")
    res = page.request.post(
        site + "/api/gists",
        headers={"X-HF-Gist": "1"},
        data={
            "title": "Sample",
            "markdown": "[Explore](hf://datasets/demo/items?split=train&offset=3)",
        },
    )
    assert res.status == 201
    page.route(
        "**/api/hub?*",
        lambda route: route.fulfill(
            json={"description": "Exercises", "fields": {"License": "mit"}}
        ),
    )

    def mock(route):
        assert "split=train" in route.request.url
        assert not route.request.headers.get("cookie")
        offset = 6 if "offset=6" in route.request.url else 3
        route.fulfill(
            json={
                "dataset": "demo/items",
                "config": "en",
                "split": "train",
                "offset": offset,
                "url": "https://huggingface.co/datasets/demo/items/viewer/en/train",
                "rows": [
                    {"label": i, "name": "<img src=missing>"}
                    for i in range(offset, min(offset + 3, 7))
                ],
                "columns": ["name", "label"],
                "total": 7,
                "nextOffset": 6 if offset == 3 else None,
                "truncated": False,
            }
        )

    page.route("**/api/dataset?*", mock)
    page.goto(res.json()["url"])
    page.tap(".hub-info")
    page.tap(".sample-rows")
    expect(page.locator(".row-grid tbody th").first).to_have_text("#3")
    expect(page.locator(".row-grid img")).to_have_count(0)
    assert "<img" in page.locator(".row-grid").text_content()
    page.tap('[data-page="next"]')
    expect(page.locator(".row-grid tbody th").first).to_have_text("#6")
    expect(page.locator('[data-page="next"]')).to_be_disabled()
    page.tap('[data-page="prev"]')
    expect(page.locator(".row-grid tbody th").first).to_have_text("#3")
    assert page.evaluate("document.documentElement.scrollWidth <= innerWidth")
    page.keyboard.press("Escape")
    expect(page.locator("#rows")).not_to_be_visible()
