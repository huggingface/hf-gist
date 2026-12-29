"""Local browser path including paste-like upload, preview, publish, read, edit.
Uses an isolated local server, with OAuth mocked at the provider boundary.
"""

import re
import shutil
from io import BytesIO

import pytest
from PIL import Image
from playwright.sync_api import expect, sync_playwright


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
        Image.new("RGB", (1250, 410), "gold").save(png, "JPEG")
        page.evaluate(
            """() => {
                const createURL = URL.createObjectURL.bind(URL);
                URL.createObjectURL = (blob) => {
                    document.querySelector('#files').dataset.blobType = blob.type;
                    return createURL(blob);
                };
            }"""
        )
        page.set_input_files(
            "#files",
            {"name": "figure.JPG", "mimeType": "image/jpeg", "buffer": png.getvalue()},
        )
        page.click('[data-panel="preview"]')
        loaded(page.locator("#preview img"), 1250)
        expect(page.locator("#files")).to_have_attribute("data-blob-type", "image/jpeg")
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


@pytest.fixture
def chrome_browser():
    chrome = shutil.which("google-chrome") or shutil.which("chromium")
    if not chrome:
        pytest.skip("Requires Chrome or Chromium")
    with sync_playwright() as pw:
        browser = pw.chromium.launch(executable_path=chrome)
        yield browser
        browser.close()


def png_bytes(size=(144, 66)):
    out = BytesIO()
    Image.new("RGB", size, "gold").save(out, "PNG")
    return out.getvalue()


def new_editor(page, site, title, markdown):
    page.goto(site + "/login/callback?code=test")
    page.get_by_role("link", name="New gist", exact=True).last.click()
    page.fill("#title", title)
    page.fill("#markdown", markdown)


def publish_gist(page, site):
    page.click("#publish")
    page.wait_for_url(re.compile(re.escape(site) + "/g/[a-z0-9]+$"))
    return page.url


def loaded(image, width):
    expect(image).to_have_js_property("naturalWidth", width)


def test_paste_drop_remove_and_open_original_on_mobile(site, chrome_browser):
    mobile = chrome_browser.new_context(
        viewport={"width": 320, "height": 760},
        is_mobile=True,
        has_touch=True,
        permissions=["clipboard-read", "clipboard-write"],
    )
    page = mobile.new_page()
    page.set_default_timeout(5000)
    png = png_bytes()
    text = "Keep this prose.\n\n\x60![image.png](image.png)\x60"
    new_editor(page, site, "Clipboard experiment", text)
    page.focus("#markdown")
    page.evaluate("document.querySelector('#markdown').setSelectionRange(0, 4)")
    assert page.evaluate("isSecureContext")
    page.evaluate(
        """bytes => navigator.clipboard.write([new ClipboardItem({
          'image/png': new Blob([new Uint8Array(bytes)], {type: 'image/png'})
        })])""",
        list(png),
    )
    page.keyboard.press("Control+v")
    expect(page.locator("#attachments .filename")).to_have_text("image.png")
    assert page.input_value("#markdown").startswith("Keep this prose.")

    # Drop a long filename twice to exercise de-duplication and narrow layout.
    # Real OS drags may also supply a supported MIME type with no file suffix.
    name = "a" * 125 + ".png"
    transfer = page.evaluate_handle(
        """({bytes, name}) => {
          const data = new DataTransfer();
          for (let i = 0; i < 2; ++i) {
            data.items.add(new File([new Uint8Array(bytes)], name, {type: 'image/png'}));
          }
          data.items.add(new File([new Uint8Array(bytes)], 'Screenshot', {type: 'image/png'}));
          return data;
        }""",
        {"bytes": list(png), "name": name},
    )
    page.dispatch_event("#markdown", "dragover", {"dataTransfer": transfer})
    expect(page.locator("#editor")).to_have_class("dragging")
    page.dispatch_event("#markdown", "drop", {"dataTransfer": transfer})
    expect(page.locator("#editor")).not_to_have_class("dragging")
    expect(page.locator("#attachments .file")).to_have_count(4)
    names = page.locator("#attachments .filename").all_text_contents()
    assert len(set(names)) == 4 and all(len(filename) <= 128 for filename in names)
    assert names[-1] == "Screenshot.png"
    page.get_by_role("button", name="Remove Screenshot.png", exact=True).click()
    fits(page)

    # Removing pasted content must not delete an authored reference inside code.
    page.evaluate(
        """() => {
          const draft = document.querySelector('#markdown');
          draft.setSelectionRange(0, 0);
        }"""
    )
    page.keyboard.insert_text("Edited: ")
    page.get_by_role("button", name="Remove image.png", exact=True).click()
    assert page.input_value("#markdown").count("![image.png](image.png)") == 1
    assert page.input_value("#markdown").startswith("Edited: Keep this prose.")
    assert page.input_value("#markdown").endswith("`![image.png](image.png)`")
    page.click('[data-panel="preview"]')
    image = page.locator("#preview img").first
    loaded(image, 144)
    local_url = image.get_attribute("src")
    assert local_url.startswith("blob:")
    image.tap()
    viewer = page.locator("#viewer")
    expect(viewer).to_be_visible()
    expect(viewer.locator("img")).to_have_js_property("width", 144)
    original = viewer.get_by_role("link", name="Open original", exact=True)
    expect(original).to_have_attribute("href", local_url)
    expect(original).to_have_attribute("target", "_blank")
    viewer.get_by_role("button", name="Zoom in").tap()
    expect(viewer.locator("img")).to_have_js_property("width", 223)
    viewer.get_by_role("button", name="Fit image").tap()
    expect(viewer.locator("img")).to_have_js_property("width", 144)
    viewer.get_by_role("button", name="Close image").tap()

    link = publish_gist(page, site)
    fits(page)
    expect(page.locator(".files a")).to_have_count(2)
    published = page.locator("article .prose img").first
    loaded(published, 144)
    published.press("Enter")
    original = viewer.get_by_role("link", name="Open original", exact=True)
    url = published.evaluate("img => img.src")
    expect(original).to_have_attribute("href", url)
    response = page.request.get(url)
    assert response.ok and response.body() == png
    with page.expect_popup() as popup:
        original.click()
    popup.value.wait_for_url(url)
    popup.value.close()
    page.keyboard.press("Escape")
    expect(viewer).not_to_be_visible()
    expect(published).to_be_focused()

    page.get_by_role("link", name="Edit", exact=True).click()
    page.click('[data-panel="preview"]')
    loaded(page.locator("#preview img").first, 144)
    page.get_by_role("button", name=f"Remove {names[1]}", exact=True).click()
    expect(page.locator("#preview img")).to_have_count(1)
    assert publish_gist(page, site) == link
    expect(page.locator(".files a")).to_have_count(1)
    page.goto(link + "/r/1")
    expect(page.locator(".files a")).to_have_count(2)
    mobile.close()


def test_hf_images_lazily_load_and_tables_stay_within_mobile_reader(
    site, chrome_browser
):
    page = chrome_browser.new_page(
        viewport={"width": 360, "height": 780}, is_mobile=True, has_touch=True
    )
    page.set_default_timeout(5000)
    path = "https://huggingface.co/datasets/example/results/resolve/"
    top = path + "abc123/accuracy.png"
    bottom = path + "main/linked.png"
    requests = []
    previews = []

    def serve_image(route):
        requests.append(route.request.url)
        assert "referer" not in route.request.headers
        route.fulfill(body=png_bytes((1250, 410)), content_type="image/png")

    page.route(path + "**", serve_image)
    page.on(
        "request",
        lambda request: (
            previews.append(request) if request.url.endswith("/api/preview") else None
        ),
    )
    table = "\n".join(
        "| " + " | ".join([cell] * 12) + " |" for cell in ("Header", "---", "Value")
    )
    markdown = (
        "![Accuracy](hf://datasets/example/results@abc123/accuracy.png)\n\n"
        + table
        + "\n\n"
        + "\n\n".join(["A paragraph to separate the illustrations."] * 150)
        + "\n\n[![Linked](hf://datasets/example/results/linked.png)](https://example.com)"
    )
    new_editor(page, site, "Hub images and mobile tables", markdown)
    page.click('[data-panel="preview"]')
    loaded(page.locator("#preview img").first, 1250)
    assert requests == [top]
    expect(page.locator("#preview img").first).to_have_attribute("decoding", "async")
    table_area = page.locator("#preview .table-scroll")
    assert table_area.evaluate("(el) => el.scrollWidth > el.clientWidth")
    fits(page)
    page.click('[data-panel="write"]')
    page.click('[data-panel="preview"]')
    loaded(page.locator("#preview img").first, 1250)
    assert len(previews) == 1

    link = publish_gist(page, site)
    # Use a fresh navigation without the composer’s scroll or focus restoration.
    page = chrome_browser.new_page(
        viewport={"width": 360, "height": 780}, is_mobile=True, has_touch=True
    )
    page.set_default_timeout(5000)
    requests.clear()
    page.route(path + "**", serve_image)
    page.goto(link)
    fits(page)
    lead = page.locator("article .prose img").first
    loaded(lead, 1250)
    assert requests == [top]
    lead.tap()
    viewer = page.locator("#viewer")
    expect(viewer).to_be_visible()
    expect(viewer.get_by_role("link", name="Open original")).to_have_attribute(
        "href", top
    )
    viewer.get_by_role("button", name="Zoom in").tap()
    assert viewer.locator("#viewer-scroll").evaluate(
        "(el) => el.scrollWidth > el.clientWidth"
    )
    viewer.get_by_role("button", name="Close image").tap()
    table_area = page.locator("article .prose .table-scroll")
    assert table_area.evaluate("(el) => el.scrollWidth > el.clientWidth")
    table_area.evaluate("(el) => el.scrollLeft = el.scrollWidth")
    assert table_area.evaluate("(el) => el.scrollLeft > 0")
    lead = page.locator("article .prose img").last
    lead.scroll_into_view_if_needed()
    loaded(lead, 1250)
    assert bottom in requests
    expect(lead.locator("..")).to_have_attribute("href", "https://example.com")
    assert lead.get_attribute("role") is None
    page.close()


def test_visibility_editor_and_revision_labels(site, chrome_browser):
    page = chrome_browser.new_page(viewport={"width": 320, "height": 760})
    page.set_default_timeout(5000)
    new_editor(page, site, "Project notes", "First draft")
    expect(page.get_by_role("radio", name="Public")).to_be_checked()
    orgs = page.get_by_role("textbox", name="Hugging Face organizations")
    expect(orgs).not_to_be_visible()
    members = page.get_by_role("radio", name="Organization members")
    members.check()
    expect(orgs).to_be_enabled()
    page.click("#publish")
    expect(orgs).to_be_focused()
    orgs.fill("Team,  Research-Lab, ")
    fits(page)
    link = publish_gist(page, site)
    badge = "Organization members: team, research-lab"
    expect(page.locator("article .visibility")).to_have_text(badge)
    fits(page)
    page.goto(site)
    expect(page.locator(".gist-list .visibility")).to_have_text(badge)
    page.get_by_role("link", name="Edit gist").click()
    expect(members).to_be_checked()
    expect(orgs).to_have_value("team, research-lab")
    page.fill("#title", "Second draft")
    with page.expect_request(lambda r: r.method == "PATCH") as update:
        assert publish_gist(page, site) == link
    assert {"visibility", "organizations"}.isdisjoint(update.value.post_data_json)
    expect(page.locator("article .visibility")).to_have_text(badge)

    edit = page.get_by_role("link", name="Edit", exact=True)
    edit.click()
    orgs.fill("team")
    assert publish_gist(page, site) == link
    expect(page.locator("article .visibility")).to_have_text(
        "Organization members: team"
    )
    edit.click()
    page.get_by_role("radio", name="Signed-in users").check()
    expect(orgs).not_to_be_visible()
    assert publish_gist(page, site) == link
    page.goto(link + "/r/1")
    expect(page.locator("article .visibility")).to_have_text("Signed-in users")
    page.goto(link)
    edit.click()
    page.get_by_role("radio", name="Public").check()
    assert publish_gist(page, site) == link
    page.goto(link + "/r/1")
    expect(page.locator("article .visibility")).to_have_text("Public")
    page.close()


def test_signed_in_reader_without_publishing_access(site, userinfo, chrome_browser):
    page = chrome_browser.new_page(viewport={"width": 360, "height": 780})
    page.set_default_timeout(5000)
    new_editor(page, site, "Team report", "Experiment details")
    page.get_by_role("radio", name="Organization members").check()
    page.fill("#organizations", "team")
    link = publish_gist(page, site)

    page.context.clear_cookies()
    userinfo.return_value = {"preferred_username": "mallory", "groups": ["other"]}
    page.goto(site + "/login/callback?code=test")
    expect(page.locator(".account summary")).to_have_text("mallory")
    expect(page.locator('a[href="/login"], a[href="/new"]')).to_have_count(0)
    expect(page.locator("main")).to_contain_text("Publishing is invite-only")
    fits(page)
    assert page.goto(link).status == 403
    expect(page.locator("body")).not_to_contain_text("Experiment details")
    expect(page.locator("article")).to_have_count(0)

    userinfo.return_value = {"preferred_username": "bob", "groups": ["team"]}
    page.goto(site + "/login/callback?code=test")
    page.goto(link)
    expect(page.locator("article")).to_contain_text("Experiment details")
    expect(page.locator("article a[href$='/edit']")).to_have_count(0)
    page.click(".account summary")
    page.get_by_role("button", name="Disconnect agents").click()
    expect(page.locator("#disconnect")).to_contain_text("bob")
    page.click("#confirm-disconnect")
    expect(page.locator("#disconnect")).not_to_be_visible()
    page.click(".account summary")
    page.get_by_role("button", name="Sign out").click()
    expect(page.locator('main a[href="/login"]')).to_be_visible()
    page.close()


def test_permanent_optional_permalink_in_editor(site, chrome_browser):
    page = chrome_browser.new_page(viewport={"width": 320, "height": 760})
    page.set_default_timeout(5000)
    new_editor(page, site, "A durable link", "Results")
    slug = page.get_by_role("textbox", name="Permalink")
    expect(slug).to_have_value("")
    slug.fill("not--valid")
    assert not slug.evaluate("(input) => input.validity.valid")
    slug.fill("first-report")
    page.click("#publish")
    canonical = site + "/@alice/first-report"
    page.wait_for_url(canonical)
    expect(page.locator("article button[data-copy]")).to_have_attribute(
        "data-copy", canonical
    )
    fits(page)
    edit = page.get_by_role("link", name="Edit", exact=True)
    id_path = edit.get_attribute("href").removesuffix("/edit")
    assert re.fullmatch(r"/g/[a-z0-9]+", id_path)
    card = site + id_path + "/r/1/card.png"
    expect(page.locator('meta[property="og:image"]')).to_have_attribute("content", card)
    expect(page.locator('meta[name="twitter:image"]')).to_have_attribute(
        "content", card
    )
    edit.click()
    expect(slug).to_have_value("first-report")
    expect(slug).not_to_be_editable()
    page.fill("#title", "Updated report")
    page.click("#publish")
    page.wait_for_url(canonical)
    expect(page.locator('[rel="canonical"]')).to_have_attribute("href", canonical)
    page.get_by_role("link", name="Rev 2", exact=True).click()
    page.wait_for_url(canonical + "/r/2")
    expect(page.locator("article button[data-copy]")).to_have_attribute(
        "data-copy", canonical + "/r/2"
    )

    new_editor(page, site, "Another report", "Results")
    slug.fill("first-report")
    page.click("#publish")
    expect(page.locator("#error")).to_contain_text("already in use")
    slug.fill("")
    opaque = publish_gist(page, site)
    page.get_by_role("link", name="Edit", exact=True).click()
    expect(slug).to_be_editable()
    slug.fill("added-later")
    page.click("#publish")
    page.wait_for_url(site + "/@alice/added-later")
    page.goto(opaque)
    expect(page.locator('[rel="canonical"]')).to_have_attribute(
        "href", site + "/@alice/added-later"
    )
    page.close()
