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


def test_hf_uri_context():
    html = render(
        """`hf://owner/code` [hf://owner/name](https://example.com)
![image](hf://datasets/owner/d/plot.png)
hf://models/x/y/../z [bad](hf://datasets/id)
```
hf://spaces/owner/space
```""",
        {},
    )
    assert 'src="https://huggingface.co/datasets/owner/d/resolve/main/plot.png"' in html
    assert 'href="https://example.com"' in html
    assert "data-hub-" not in html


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
    html = render("hf://buckets/run/artifacts/log.csv", {})
    assert 'href="https://huggingface.co/buckets/run/artifacts/resolve/log.csv"' in html
