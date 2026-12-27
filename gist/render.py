"""Render untrusted gist Markdown. Never pass through author-supplied HTML."""

import json
import math
import re
from html import escape
from urllib.parse import quote, unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from mdit_py_plugins.anchors import anchors_plugin
from mdit_py_plugins.anchors.index import slugify
from mdit_py_plugins.colon_fence import colon_fence_plugin
from mdit_py_plugins.gfm import gfm_plugin
from pygments import highlight
from pygments.formatters.html import HtmlFormatter
from pygments.lexers import get_lexer_by_name

_FILE = re.compile(r"[\w.-]+")
_REPO = re.compile(r"[\w-][\w.-]{0,95}/[\w-][\w.-]{0,95}", re.ASCII)
_KINDS = {
    "datasets": "dataset",
    "spaces": "space",
    "buckets": "bucket",
    "models": "model",
}
_HIGHLIGHT = {
    "python",
    "py",
    "js",
    "javascript",
    "ts",
    "typescript",
    "rust",
    "go",
    "c",
    "cpp",
    "java",
    "html",
    "css",
    "json",
    "yaml",
    "toml",
    "sql",
    "bash",
    "sh",
    "shell",
    "diff",
}
_TABLE = (
    '<div class="table-scroll" role="region" aria-label="Table" tabindex="0"><table>\n'
)
_END_TABLE = "</table></div>\n"


_BARE_HF = re.compile(r"""hf://[^\s<>'"()\[\]{}*`|\\]{1,4091}""", re.IGNORECASE)


def _hf_web(uri: str, image: bool = False) -> str:
    """Resolve a Hub filesystem URI without fetching its contents."""
    raw, _, fragment = uri[5:].partition("#")
    raw, _, query = raw.partition("?")
    segments = raw.split("/")
    first = segments[0].lower()
    kind = _KINDS.get(first, first)
    if kind in _KINDS.values():
        segments.pop(0)
    else:
        kind = "model"
    if len(segments) < 2:
        return ""
    owner, name = segments[:2]
    name, at, revision = name.partition("@")
    repo = f"{owner}/{name}"
    if not _REPO.fullmatch(repo) or ".." in repo or (at and not revision):
        return ""
    path = "/".join(segments[2:])
    for part in unquote(revision + "/" + path).split("/"):
        if part in (".", "..") or "\\" in part:
            return ""
    prefix = "" if kind == "model" else f"{kind}s/"
    url = f"https://huggingface.co/{prefix}{repo}"
    if kind == "bucket":
        if revision or (image and not path):
            return ""
        if path:
            is_file = image or "." in path.split("/")[-1]
            url += ("/resolve/" if is_file else "/tree/") + path
    elif revision or path:
        view = (
            "tree" if not path or path.endswith("/") else "resolve" if image else "blob"
        )
        url += f"/{view}/{revision or 'main'}"
        if path:
            url += "/" + path
    if query:
        url += "?" + query
    if fragment:
        url += "#" + fragment
    return quote(url, safe=":/?#%&=@-._~+")


def _bare_hf(state, silent):
    if silent or state.linkLevel:
        return False
    pos = state.pos
    match = _BARE_HF.match(state.src, pos, state.posMax)
    if not match or (pos and state.src[pos - 1].isalnum()):
        return False
    text = match[0].rstrip(".,;:!?~")
    if not _hf_web(text):
        return False
    state.push("link_open", "a", 1).attrSet("href", text)
    state.push("text", "", 0).content = text
    state.push("link_close", "a", -1)
    state.pos += len(text)
    return True


def _url(raw: str, files: dict[str, str], image: bool = False) -> str:
    """Allow only known attachment names, document fragments and safe schemes."""
    if not raw or len(raw) > 4096:
        return ""
    if raw[:5].lower() == "hf://":
        return _hf_web(raw, image)
    if raw.startswith("#") and not image:
        return "#g-" + raw[1:]
    name = unquote(raw.removeprefix("./"))
    if _FILE.fullmatch(name) and name in files and name not in (".", ".."):
        raw = files[name]
        if raw == name or raw.startswith("/g/"):
            return raw
    if "\\" in raw or any(c.isspace() or ord(c) < 32 for c in raw):
        return ""
    try:
        parts = urlsplit(raw)
        if parts.scheme == "mailto" and not image:
            return raw
        if (
            parts.hostname
            and "%" not in parts.hostname
            and parts.username is None
            and (parts.scheme == "https" or (parts.scheme == "http" and not image))
        ):
            return raw
    except ValueError:
        pass
    return ""


def _hub(url: str) -> tuple[str, str] | None:
    parts = urlsplit(url)
    if parts.scheme not in ("https", "http") or parts.netloc.lower() not in {
        "huggingface.co",
        "www.huggingface.co",
        "hf.co",
    }:
        return None
    path = parts.path.strip("/").split("/")
    if path[0] in {
        "api",
        "docs",
        "blog",
        "organizations",
        "collections",
        "settings",
        "papers",
        "learn",
        "join",
        "tasks",
        "posts",
        "new",
        "search",
    }:
        return None
    kind = _KINDS.get(path[0])
    repo = "/".join(path[1:3] if kind else path[:2])
    if _REPO.fullmatch(repo) and ".." not in repo:
        return kind or "model", repo
    return None


def _code(body: str, lang: str) -> str:
    lang = lang.split(maxsplit=1)[0].lower() if lang.strip() else ""
    if not re.fullmatch(r"[\w+#.-]{1,32}", lang):
        lang = ""
    if lang in _HIGHLIGHT and len(body) <= 16_384:
        lexer = get_lexer_by_name(lang, stripnl=False, ensurenl=False)
        content = highlight(body, lexer, HtmlFormatter(nowrap=True))
    else:
        content = escape(body)
    return (
        f'<div class="code-block"><div class="code-tools"><span>{lang or "text"}</span>'
        '<button type="button" class="copy-code" aria-live="polite">Copy</button></div>'
        f'<pre tabindex="0"><code class="language-{lang or "text"}">{content}</code></pre></div>\n'
    )


def _metrics(source: str) -> str | None:
    rows = []
    for line in source.strip().splitlines():
        if not line.strip():
            continue
        cells = [v.strip() for v in line.strip().strip("|").split("|")]
        if len(rows) >= 12 or len(cells) not in (2, 3) or not all(cells[:2]):
            return None
        label, value, delta = (cells + [""])[:3]
        direction = (
            "up"
            if delta.startswith("+")
            else "down"
            if delta.startswith(("-", "−"))
            else ""
        )
        change = f'<span class="{direction}">{escape(delta)}</span>' if delta else ""
        rows.append(
            f"<div><dt>{escape(label)}</dt><dd>{escape(value)}{change}</dd></div>"
        )
    return '<dl class="metrics">' + "".join(rows) + "</dl>\n" if rows else None


def _text(value: object) -> str:
    if not isinstance(value, str) or len(value) > 200:
        raise ValueError
    # json.loads can produce isolated UTF-16 surrogates from ASCII escapes.
    return escape(value.encode("utf-8", "replace").decode())


def _bars(labels, series, low, high):
    out = ['<div class="chart-bars">']
    baseline = -100 * low / (high - low)
    for i, label in enumerate(labels):
        out.append(f'<div class="bar-group"><strong>{_text(label)}</strong>')
        for j, item in enumerate(series):
            v = item["values"][i]
            w = 100 * v / (high - low)
            start = baseline + min(w, 0)
            out.append(
                f'<div class="bar-row series-{j}">'
                f'<svg width="100%" height="16" role="img" aria-label="{_text(item["name"])}">'
                f"<title>{_text(item['name'])}</title>"
                f'<rect x="{start:g}%" width="{abs(w):g}%" y="1" height="14" rx="3"/>'
                f"</svg><span>{v:,}</span></div>"
            )
        out.append("</div>")
    return "".join(out) + "</div>"


def _lines(labels, series, low, high):
    # Keep type and markers at a fixed size; scale the lines to the available width.
    step = (high - low) / 4
    scale = 10 ** math.floor(math.log10(step))
    step = next(n * scale for n in (1, 2, 2.5, 5, 10, 20) if n * scale >= step)
    lo, hi = math.floor(low / step), math.ceil(high / step)
    ticks = [i * step for i in range(hi, lo - 1, -1)]
    axis, grid = [], []
    for i, tick in enumerate(ticks):
        y = 12 + 152 * i / (hi - lo)
        axis.append(f'<text x="100%" y="{y + 4:g}" text-anchor="end">{tick:.4g}</text>')
        grid.append(f'<line x2="100%" y1="{y:g}" y2="{y:g}"/>')

    count = len(labels)
    width = max(42, min(108, 8 + 7 * max(map(len, labels))))
    xs = [100 * (i + 0.5) / count for i in range(count)]
    out = [
        '<div class="chart-lines" aria-hidden="true">',
        f'<svg width="{8 * max(len(f"{v:.4g}") for v in ticks)}" height="196">{"".join(axis)}</svg>',
        '<div class="line-scroll">',
        f'<svg width="{width * count}" height="196">{"".join(grid)}',
    ]
    for x, label in zip(xs, labels):
        short = label[:12] + "…" if len(label) > 13 else label
        out.append(
            f'<text x="{x:g}%" y="187" text-anchor="middle">{_text(short)}</text>'
        )
    for j, item in enumerate(series):
        values = item["values"]
        ys = [12 + 152 * (hi - v / step) / (hi - lo) for v in values]
        points = " ".join(f"{x:g},{y:g}" for x, y in zip(xs, ys))
        out.append(
            f'<g class="series-{j}"><svg viewBox="0 0 100 196" preserveAspectRatio="none">'
            f'<polyline vector-effect="non-scaling-stroke" points="{points}"/></svg>'
        )
        for x, y, label, v in zip(xs, ys, labels, values):
            out.append(
                f'<circle cx="{x:g}%" cy="{y:g}" r="4"><title>{_text(label)} · '
                f"{_text(item['name'])}: {v:,}</title></circle>"
            )
        out.append("</g>")
    out.append("</svg></div></div><details><summary>View data</summary>" + _TABLE)
    out.append("<thead><tr><th>Label</th>")
    out.extend(f"<th>{_text(s['name'])}</th>" for s in series)
    out.append("</tr></thead><tbody>")
    for i, label in enumerate(labels):
        out.append(f"<tr><th>{_text(label)}</th>")
        out.extend(f"<td>{s['values'][i]:,}</td>" for s in series)
        out.append("</tr>")
    out.append("</tbody>" + _END_TABLE + "</details>")
    return "".join(out)


def _chart(source: str) -> str | None:
    if len(source) > 32_768:
        return None
    try:
        data = json.loads(source)
        kind = data["type"]
        labels, series = data["labels"], data["series"]
        if (
            kind not in ("bar", "line")
            or not isinstance(labels, list)
            or not isinstance(series, list)
        ):
            return None
        if not (1 <= len(labels) <= 60 and 1 <= len(series) <= 6):
            return None
        for label in labels:
            _text(label)
        legend, numbers = [], [0]
        for index, item in enumerate(series):
            values = item["values"]
            if not isinstance(values, list) or len(values) != len(labels):
                return None
            for value in values:
                if type(value) not in (int, float) or not math.isfinite(value):
                    return None
                if value and not 1e-100 <= abs(value) <= 1e100:
                    return None
                numbers.append(value)
            legend.append(f'<span class="series-{index}">{_text(item["name"])}</span>')
        title = _text(data.get("title", ""))
        low, high = min(numbers), max(numbers)
        draw = _bars if kind == "bar" else _lines
        plot = draw(labels, series, low, high if low != high else 1)
        return (
            f'<figure class="chart chart-{kind}"><figcaption>{title}</figcaption>'
            f'<div class="chart-key">{"".join(legend)}</div>{plot}</figure>\n'
        )
    except (KeyError, TypeError, ValueError, OverflowError, RecursionError):
        return None


def _destination(token, attr, env):
    # A long reference definition can be reused thousands of times in one gist.
    raw = token.attrs[attr]
    env["link_budget"] -= len(raw) + len(token.attrs.get("title", ""))
    if env["link_budget"] < 0:
        return ""
    return _url(raw, env["files"], image=attr == "src")


def _disclosures(state):
    """Recognize only balanced, standalone model-card details/summary paragraphs."""
    stack = []
    for i, token in enumerate(state.tokens):
        if token.type != "paragraph_open" or token.level:
            continue
        text = state.tokens[i + 1].content.strip()
        match = re.fullmatch(
            r"<details( open)?>\s*<summary>(.+)</summary>", text, re.IGNORECASE
        )
        if match:
            stack.append((i, match))
        elif stack and text.lower() == "</details>":
            start, match = stack.pop()
            # Copy text only; never pass through arbitrary HTML or attributes.
            label = re.sub(
                r"</?(?:b|strong|code|i|em)>", "", match[2], flags=re.IGNORECASE
            )
            attr = " open" if match[1] else ""
            opening = (
                f'<details class="disclosure"{attr}><summary>{escape(label)}</summary>'
            )
            for pos, markup in [(start, opening), (i, "</details>")]:
                state.tokens[pos].hidden = state.tokens[pos + 2].hidden = True
                inner = state.tokens[pos + 1]
                inner.type = "disclosure"
                inner.content = markup


class _Renderer(RendererHTML):
    def disclosure(self, tokens, idx, options, env):
        return tokens[idx].content + "\n"

    def table_open(self, tokens, idx, options, env):
        return _TABLE

    def table_close(self, tokens, idx, options, env):
        return _END_TABLE

    def link_open(self, tokens, idx, options, env):
        token = tokens[idx]
        if token.attrGet("class") == "header-anchor":
            token.attrSet("aria-label", "Link to section")
            return self.renderToken(tokens, idx, options, env)

        url = _destination(token, "href", env)
        if not url:
            token.attrs.clear()
        else:
            token.attrSet("href", url)
            token.attrSet("rel", "ugc noopener noreferrer")
            if hub := _hub(url):
                kind, repo = hub
                token.attrSet("class", "hub-link")
                token.attrSet("data-hub-id", repo)
                token.attrSet("data-hub-kind", kind)
                # Links cannot nest. Put the info button beside, never inside, the link.
                for i in range(idx + 1, len(tokens)):
                    if tokens[i].type == "link_close":
                        tokens[i].meta["hub"] = hub
                        break
        return self.renderToken(tokens, idx, options, env)

    def link_close(self, tokens, idx, options, env):
        if hub := tokens[idx].meta.get("hub"):
            kind, repo = hub
            return (
                '</a><button type="button" class="hub-info" aria-expanded="false" '
                f'aria-label="Preview Hugging Face {kind} {escape(repo)}">'
                "</button>"
            )
        return "</a>"

    def image(self, tokens, idx, options, env):
        token = tokens[idx]
        url = _destination(token, "src", env)
        if not url:
            return escape(token.content)
        token.attrSet("src", url)
        token.attrSet("loading", "lazy")
        token.attrSet("decoding", "async")
        token.attrSet("referrerpolicy", "no-referrer")
        return super().image(tokens, idx, options, env)

    def fence(self, tokens, idx, options, env):
        token = tokens[idx]
        if token.info.strip() == "chart":
            return _chart(token.content) or _code(token.content, "chart")
        return _code(token.content, token.info)

    def code_block(self, tokens, idx, options, env):
        return _code(tokens[idx].content, "")

    def metrics(self, tokens, idx, options, env):
        token = tokens[idx]
        if token.info.strip() == "metrics":
            return _metrics(token.content) or _code(token.content, "metrics")
        return _code(token.content, token.info)


_md = (
    MarkdownIt("commonmark", {"html": False}, renderer_cls=_Renderer)
    .use(gfm_plugin, front_matter=True)
    .use(
        anchors_plugin,
        max_level=6,
        slug_func=lambda title: "g-" + slugify(title),
        permalink=True,
        permalinkBefore=False,
        permalinkSymbol="#",
    )
    .use(colon_fence_plugin)
)
_md.core.ruler.push("disclosures", _disclosures)
_md.inline.add_terminator_char("h")
_md.inline.add_terminator_char("H")
_md.inline.ruler.push("bare_hf", _bare_hf)
_md.renderer.rules["colon_fence"] = _md.renderer.rules["metrics"]


def render(markdown: str, files: dict[str, str]) -> str:
    """Render to HTML for `.prose`; `files` maps names to revision URLs or preview names."""
    try:
        return _md.render(markdown, {"files": files, "link_budget": 2_000_000})
    except RecursionError:
        return _code(markdown, "text")
