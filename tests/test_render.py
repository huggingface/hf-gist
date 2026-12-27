import json
from html.parser import HTMLParser

import pytest

from gist.render import render


class _Markup(HTMLParser):
    def __init__(self, html):
        super().__init__()
        self.tags = []
        self.feed(html)

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, dict(attrs)))


def test_article_features():
    html = render(
        """## Results

[Jump](#results) **bold** ~~old~~ `code` [source][s].[^a]

| Trial | Accuracy |
| --- | ---: |
| A | 42% |

> [!TIP]
> Check the source.

- [x] Verified

## Results

[^a]: Footnote

[s]: https://example.com/
""",
        {},
    )
    assert 'id="g-results"' in html and 'id="g-results-1"' in html
    assert 'href="#g-results"' in html
    assert "<strong>bold</strong>" in html
    assert "<s>old</s>" in html
    assert "<code>code</code>" in html
    assert 'href="https://example.com/"' in html
    assert 'class="table-scroll"' in html and "<td>A</td>" in html
    assert "markdown-alert-tip" in html
    assert 'type="checkbox"' in html and "disabled" in html
    assert 'class="footnotes"' in html and 'href="#fn1"' in html


def test_html_and_untrusted_urls():
    md = r"""
<script>alert(1)</script>
<img src=x onerror=alert(1)>

[one](javascript:alert(1)) [two](java&#115;cript:foo) [three](ftp://example.com)
[four](//example.com/path) [five](data:image/png;base64,AAAA)
[six](file:///etc/passwd) [seven](/login) [eight](https://[invalid/)
![one](data:image/png;base64,AAAA)
![two](http://example.com/pixel.gif)
![three](../image.png)
[x](bad.md)
"""
    html = render(md, {"bad.md": "javascript:evil()"})
    assert "&lt;script&gt;" in html
    for tag, attrs in _Markup(html).tags:
        assert tag not in ("script", "img")
        assert "href" not in attrs


@pytest.mark.parametrize("invalid", [" ", "\\", "\x00", "\x1f", "\xa0", "\u2028"])
def test_attachment_urls_reject_whitespace_controls_and_backslashes(invalid):
    html = render(
        "[report](report.csv)", {"report.csv": f"https://example.com/a{invalid}b"}
    )
    assert not any("href" in attrs for _, attrs in _Markup(html).tags)


def test_safe_links_and_images():
    urls = {
        "plot.png": "https://gist.example/g/id/r/1/files/plot.png",
        "raw.csv": "/g/id/r/1/files/raw.csv",
        "preview.jpg": "preview.jpg",
    }
    html = render(
        """![chart](./plot.png) [Download](raw.csv) ![](preview.jpg)

![plot](https://example.com/x.png "test&quot; onerror=&quot;test")
[ref](https://example.com/a?x=1&y=2)""",
        urls,
    )
    assert f'src="{urls["plot.png"]}"' in html
    assert f'href="{urls["raw.csv"]}"' in html
    assert 'src="preview.jpg"' in html
    assert 'href="https://example.com/a?x=1&amp;y=2"' in html
    assert 'rel="ugc noopener noreferrer"' in html
    for tag, attrs in _Markup(html).tags:
        if tag == "img":
            assert attrs["loading"] == "lazy"
            assert attrs["referrerpolicy"] == "no-referrer"
            assert "onerror" not in attrs


@pytest.mark.parametrize(
    ("prefix", "kind"),
    [
        ("", "model"),
        ("spaces/", "space"),
        ("datasets/", "dataset"),
        ("buckets/", "bucket"),
    ],
)
def test_hub_metadata(prefix, kind):
    repo = "org-name/ab.C-d_2"
    html = render(
        f"https://huggingface.co/{prefix}{repo}/tree/main\n\n"
        f"[**test**](https://hf.co/{prefix}{repo}?q=1)",
        {},
    )
    assert html.count(f'data-hub-kind="{kind}"') == 2
    assert html.count(f'data-hub-id="{repo}"') == 2
    assert html.count('</a><button type="button" class="hub-info"') == 2


@pytest.mark.parametrize(
    "url",
    [
        "https://huggingface.co.example.com/org/repo",
        "https://huggingface.co@x.invalid/org/repo",
        "https://huggingface.co/docs/hub",
        "https://huggingface.co/papers/trending",
        "https://huggingface.co/papers/2405.02730/extra",
        "https://huggingface.co/collections/owner",
        "https://huggingface.co/collections/owner/reviews-123/extra",
        "https://hf.co/collections/owner/%2e%2e",
        "https://huggingface.co/api/models/foo/bar",
        "https://huggingface.co/spaces/org",
        "https://huggingface.co/a/..",
    ],
)
def test_not_hub(url):
    assert "data-hub-" not in render(f"[link]({url})", {})


def test_copyable_code_and_fence_escaping():
    html = render(
        """```python
print("<evil>")
```
```"><evil>
<script>1</script>
```""",
        {},
    )
    assert "<evil>" not in html and "<script>" not in html
    assert 'class="language-python"><span' in html
    assert html.count('class="copy-code"') == 2


def test_multiple_highlighted_fences_are_independent():
    python = '```python\nprint("<first>")\n```\n'
    json_fence = '```json\n{"key": "<second>"}\n```\n'
    assert render(python + json_fence + python, {}) == (
        render(python, {}) + render(json_fence, {}) + render(python, {})
    )
    assert "<first>" not in render(python, {})
    assert "<second>" not in render(json_fence, {})


def test_highlight_budget_counts_bytes_and_resets_for_each_document(monkeypatch):
    # 16 KiB UTF-8 per fence, but only about 8K code points.
    body = "é" * 8190 + "<x>\n"
    fence = f"```python\n{body}```\n\n"
    monkeypatch.setattr(
        "gist.render.highlight", lambda *args: "<span>highlighted</span>"
    )
    html = render(fence * 7 + "```python\nlast\n```", {})
    assert html.count("<span>highlighted</span>") == 6
    assert "&lt;x&gt;" in html and "<x>" not in html
    assert ">last\n</code>" in html
    assert "<span>highlighted</span>" in render(fence, {})


def test_metrics():
    html = render(
        """:::metrics
Latency | 3.2s | -12%
Accuracy | 86% | +4 pp
<evil> | A & B
:::""",
        {},
    )
    assert '<dl class="metrics">' in html
    assert '<span class="up">+4 pp</span>' in html
    assert '<span class="down">-12%</span>' in html
    assert "&lt;evil&gt;" in html and "A &amp; B" in html
    assert "<pre" in render(":::metrics\nbad\n:::", {})


def _render_chart(**params):
    chart = {
        "type": "bar",
        "title": "<script>",
        "labels": ["X", "Y"],
        "series": [{"name": '"></title><script>', "values": [-2, 3]}],
    }
    return render("```chart\n" + json.dumps(chart | params) + "\n```", {})


def test_charts():
    html = _render_chart()
    assert '<figure class="chart chart-bar">' in html
    assert 'x="0%" width="40%"' in html and 'x="40%" width="60%"' in html
    assert "<script>" not in html and "&lt;script&gt;" in html
    html = _render_chart(type="line", labels=["</text><script>", "\ud800"])
    assert "<polyline" in html and "<table>" in html and "<td>-2</td>" in html
    assert "<script>" not in html
    html.encode()
    for kind in ("line", "bar"):
        html = _render_chart(
            type=kind, labels=["A"], series=[{"name": "Z", "values": [0]}]
        )
        assert "<svg" in html and "nan" not in html


@pytest.mark.parametrize(
    "invalid",
    [
        {"labels": []},
        {"labels": ["A"] * 61},
        {"type": "pie"},
        {"series": []},
        {"series": [{"name": "m", "values": [1]}]},
        {"series": [{"name": "m", "values": [True, False]}]},
        {"series": [{"name": "m", "values": [1, float("inf")]}]},
        {"series": [{"name": "m", "values": [float("nan"), 1]}]},
        {"series": [{"name": "m", "values": ["<evil>", 1]}]},
        {"series": [{"name": "m", "values": [1, 2]}] * 7},
        {"labels": [{}, "b"]},
        {"series": [1]},
        {"title": 1},
    ],
)
def test_invalid_chart_renders_as_escaped_code(invalid):
    html = _render_chart(**invalid)
    assert "<pre" in html and "&lt;script&gt;" in html
    assert "<figure" not in html and "<script>" not in html


@pytest.mark.parametrize(
    ("uri", "web", "kind"),
    [
        ("ModelOrg/Name", "ModelOrg/Name", "model"),
        ("model/ModelOrg/Name@v1", "ModelOrg/Name/tree/v1", "model"),
        ("models/ModelOrg/Name@v1/a/b.json", "ModelOrg/Name/blob/v1/a/b.json", "model"),
        ("ModelOrg/Name@refs/pr/10", "ModelOrg/Name/tree/refs%2Fpr%2F10", "model"),
        (
            "datasets/ModelOrg/Name@refs/convert/parquet/data.parquet?download=1#x",
            "datasets/ModelOrg/Name/blob/refs%2Fconvert%2Fparquet/data.parquet?download=1#x",
            "dataset",
        ),
        ("dataset/ModelOrg/Name", "datasets/ModelOrg/Name", "dataset"),
        (
            "datasets/ModelOrg/Name/data.csv",
            "datasets/ModelOrg/Name/blob/main/data.csv",
            "dataset",
        ),
        ("space/ModelOrg/Name", "spaces/ModelOrg/Name", "space"),
        ("spaces/ModelOrg/Name", "spaces/ModelOrg/Name", "space"),
        ("bucket/ModelOrg/Name", "buckets/ModelOrg/Name", "bucket"),
        ("buckets/ModelOrg/Name/data", "buckets/ModelOrg/Name/tree/data", "bucket"),
    ],
)
def test_hf_uri(uri, web, kind):
    html = render(f"See hf://{uri}, [named](hf://{uri}) or <hf://{uri}>.", {})
    assert html.count(f'href="https://huggingface.co/{web}"') == 3
    assert html.count(f'data-hub-kind="{kind}"') == 3
    assert html.count('data-hub-id="ModelOrg/Name"') == 3
    assert f">hf://{uri}</a>" in html and ">named</a>" in html


@pytest.mark.parametrize(
    ("uri", "target", "kind", "repo"),
    [
        ("hf://models/gpt2", "gpt2", "model", "gpt2"),
        ("hf://model/gpt2/", "gpt2", "model", "gpt2"),
        (
            "hf://models/gpt2@v1/config.json",
            "gpt2/blob/v1/config.json",
            "model",
            "gpt2",
        ),
        ("hf://datasets/squad", "datasets/squad", "dataset", "squad"),
        (
            "hf://datasets/squad@main/data.csv",
            "datasets/squad/blob/main/data.csv",
            "dataset",
            "squad",
        ),
        (
            "hf://datasets/org/ds/viewer/default/train?row=5#preview",
            "datasets/org/ds/viewer/default/train?row=5#preview",
            "dataset",
            "org/ds",
        ),
        (
            "hf://datasets/org/ds@main/viewer/default/train",
            "datasets/org/ds/blob/main/viewer/default/train",
            "dataset",
            "org/ds",
        ),
    ],
)
def test_legacy_and_viewer_hf_uris(uri, target, kind, repo):
    html = render(f"See {uri}, [named]({uri}) and <{uri}>.", {})
    assert html.count(f'href="https://huggingface.co/{target}"') == 3
    assert html.count(f'data-hub-kind="{kind}"') == 3
    assert html.count(f'data-hub-id="{repo}"') == 3


@pytest.mark.parametrize(
    ("url", "repo"),
    [
        ("http://hf.co/datasets/squad?x=1", "squad"),
        ("https://huggingface.co/gpt2/resolve/main/config.json", "gpt2"),
        ("https://huggingface.co/org/blob/tree/main", "org/blob"),
        ("https://huggingface.co/datasets/org/viewer", "org/viewer"),
        ("https://huggingface.co/org-profile", None),
        ("http://huggingface.co/-org/repo", None),
    ],
)
def test_hub_http_links_keep_the_destination(url, repo):
    html = render(f"[named]({url})", {})
    assert f'href="{url}"' in html
    if repo is None:
        assert "data-hub-id" not in html
    else:
        assert f'data-hub-id="{repo}"' in html


@pytest.mark.parametrize(
    ("kind", "resource", "canonical"),
    [
        ("paper", "2405.02730v2", "2405.02730"),
        ("paper", "1301.0001", "1301.0001"),
        ("collection", "owner/reviews-123", "owner/reviews-123"),
    ],
)
def test_hf_site_previews(kind, resource, canonical):
    uri = f"hf://{kind}s/{resource}"
    web = f"https://hf.co/{kind}s/{resource}?query=1#section"
    html = render(
        f"{uri}, [named]({uri}) and <{uri}>. ![image]({uri}) [web]({web})", {}
    )
    assert html.count(f'href="https://huggingface.co/{kind}s/{canonical}"') == 3
    assert f'href="{web}"' in html
    assert html.count(f'data-hub-kind="{kind}"') == 4
    assert html.count(f'data-hub-id="{canonical}"') == 4
    assert html.count('class="hub-info"') == 4
    assert "<img" not in html


@pytest.mark.parametrize(
    ("path", "target"),
    [
        ("docs", "docs"),
        ("docs/hub", "docs/hub"),
        (
            "docs/transformers/v4.0/en/main_classes/model.md#parameters",
            "docs/transformers/v4.0/en/main_classes/model#parameters",
        ),
    ],
)
def test_hf_site_routes_are_links_only(path, target):
    uri = f"hf://{path}"
    html = render(f"{uri}, [named]({uri}) and <{uri}>. ![image]({uri})", {})
    assert html.count(f'href="https://huggingface.co/{target}"') == 3
    assert "data-hub-" not in html
    assert "<img" not in html


@pytest.mark.parametrize(
    "path",
    [
        "collections/owner",
        "collections/owner/reviews-123/extra",
        "collections/owner/..",
        "papers/not-a-paper",
        "papers/2405.02730/extra",
        "docs/hub/%2e%2e/a",
        "docs/hub/...md/a/..",
        "docs/hub/...md",
        "models/-org/repo",
        "models/owner/-repo",
        "models/-gpt2",
        "spaces/demo",
        "buckets/run",
        "buckets/org/bucket@main/log.csv",
        "models/owner/repo@refs/pr/10/%2e%2e/readme.md",
        "datasets/owner/repo@refs/convert/../data.parquet",
        "models/gpt2@",
        "models/owner/repo@refs%2F..%2Fmain/readme.md",
        "models/owner/repo@v1/dir%2Ffile.png",
        "models/owner/repo@v1/dir%5Cfile.png",
        "models/owner/repo@v1/file%00.png",
    ],
)
def test_invalid_hf_site_and_repo_routes_remain_unlinked(path):
    html = render(f"[named](hf://{path})", {})
    assert "href=" not in html


@pytest.mark.parametrize(
    "path",
    [
        "models/gpt2",
        "models/org/repo",
        "models/org/repo@v1",
        "models/org/repo@refs/pr/10",
        "datasets/org/repo@refs/convert/parquet",
        "buckets/org/bucket@refs/pr/10/img.png",
        "models/org/repo@v1/folder/",
        "datasets/org/repo",
        "datasets/org/repo/viewer/default/train?row=5",
        "spaces/org/space/",
        "buckets/org/bucket",
        "buckets/org/bucket/folder/",
    ],
)
def test_hf_images_require_file_paths(path):
    html = render(f"![image](hf://{path})", {})
    assert "<img" not in html


def test_hf_uri_context():
    html = render(
        """`hf://owner/code` [hf://owner/name](https://example.com)
![image](hf://datasets/owner/d/plot.png)
hf://models/x/y/../z [bad](hf://spaces/id)
```
hf://spaces/owner/space
```""",
        {},
    )
    assert 'src="https://huggingface.co/datasets/owner/d/resolve/main/plot.png"' in html
    assert 'href="https://example.com"' in html
    assert "data-hub-" not in html


@pytest.mark.parametrize(
    ("repo", "revision", "target"),
    [
        ("models/gpt2", "refs/pr/10", "gpt2"),
        ("spaces/org/demo", "refs%2Fpr%2F10", "spaces/org/demo"),
        ("datasets/squad", "refs/convert/parquet", "datasets/squad"),
    ],
)
def test_special_hf_revision_file_and_image(repo, revision, target):
    uri = f"hf://{repo}@{revision}/plots/fold%201.png"
    html = render(f"[plot]({uri}) ![plot]({uri})", {})
    path = revision.replace("/", "%2F") + "/plots/fold%201.png"
    assert f'href="https://huggingface.co/{target}/blob/{path}"' in html
    assert f'src="https://huggingface.co/{target}/resolve/{path}"' in html


def test_pinned_hf_file_and_image():
    repo = "harness-hub/Qwen4-35B-A3B-fast-agent-ptc-adapted"
    rev = "877d23e64c50c44fb90497df4b4d499006dd0409"
    uri = f"hf://models/{repo}@{rev}/accuracy.png"
    raw = f"https://huggingface.co/{repo}/resolve/{rev}/accuracy.png"
    html = render(f"{uri}\n\n![accuracy]({uri}) [raw]({raw})", {})
    assert f'href="https://huggingface.co/{repo}/blob/{rev}/accuracy.png"' in html
    assert f'src="{raw}" alt="accuracy"' in html
    assert f'href="{raw}"' in html


def test_bare_hf_after_prose_keeps_punctuation_and_path_encoding():
    uri = "Hf://datasets/owner/benchmark@refs%2Fpr%2F42/scores/fold%20A%281%29.csv"
    html = render(
        f"High-throughput history ({uri}), not pre{uri}; then **{uri}**."
        "\n\nSee www.example.com and https://example.org.",
        {},
    )
    dest = (
        "https://huggingface.co/datasets/owner/benchmark/blob/refs%2Fpr%2F42/"
        "scores/fold%20A%281%29.csv"
    )
    assert html.count(f'href="{dest}"') == 2
    assert "High-throughput history (" in html
    assert f"</button>), not pre{uri}; then <strong>" in html
    assert "</button></strong>." in html
    assert 'href="http://www.example.com"' in html
    assert 'href="https://example.org"' in html


def test_yaml_front_matter_is_omitted():
    html = render("---\nlanguage:\n- en\ntags: [private]\n---\n\n## Introduction", {})
    assert "private" not in html
    assert "Introduction" in html and "<hr" not in html


def test_multiple_charts_are_independent():
    md = """```chart
{"type":"line","labels":["A","B"],"series":[{"name":"One","values":[1,2]}]}
```
```chart
{"type":"line","labels":["X"],"series":[{"name":"Two","values":[3]}]}
```"""
    html = render(md, {})
    assert html.count("<figure") == html.count("<polyline") == 2
    first, second = html.split("</figure>")[:2]
    assert "One" in first and "Two" not in first
    assert "Two" in second and "One" not in second
    assert " id=" not in html


def test_model_card_disclosure_escapes_label():
    html = render(
        """<details open>
<summary><b>Serve <code>fast-agent</code></b><script>x</script></summary>

## Settings

`max_tokens`

</details>""",
        {},
    )
    assert '<details class="disclosure" open><summary>Serve fast-agent' in html
    assert "<script>" not in html
    assert "<code>max_tokens</code>" in html
    assert html.rstrip().endswith("</details>")
    assert "<details" not in render("<details>\n<summary>Missing close</summary>", {})


def test_bucket_artifacts():
    uri = "hf://buckets/run/artifacts/plots/score.png"
    html = render(f"{uri} [plot]({uri}) ![plot]({uri})", {})
    base = "https://huggingface.co/buckets/run/artifacts"
    assert html.count(f'href="{base}/tree/plots/score.png"') == 2
    assert f'src="{base}/resolve/plots/score.png"' in html
