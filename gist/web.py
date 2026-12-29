"""One application and one writer per mounted bucket."""

import asyncio
import hashlib
import os
from contextlib import asynccontextmanager
from functools import lru_cache
from pathlib import Path
from threading import Lock
from typing import Annotated

from cachetools import LRUCache, cached
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse, RedirectResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as HTTPError
from starlette.middleware.gzip import GZipMiddleware
from starlette.routing import Route

from .access import Organizations, Viewer, Visibility
from .agent_oauth import AgentOAuth
from .auth import Auth
from .card import social_card
from .dataset import DatasetQuery
from .hub import Hub
from .metrics import Views
from .ptc import build_mcp
from .render import render
from .store import Store

HERE = Path(__file__).parent
TEMPLATES = Jinja2Templates(directory=HERE / "templates")
# Version the small static bundle together so relative CSS URLs stay in sync.
STATIC = HERE / "static"
digest = hashlib.sha256()
for asset in sorted(STATIC.iterdir()):
    if asset.is_file():
        digest.update(asset.name.encode() + b"\0" + asset.read_bytes() + b"\0")
ASSET_PREFIX = "/static/" + digest.hexdigest()[:16]
TEMPLATES.env.globals["assets"] = ASSET_PREFIX
BODY_LIMIT = 24 * 1024**2
CSP = (
    "default-src 'self'; script-src 'self'; style-src 'self'; style-src-attr 'unsafe-inline'; "
    "img-src 'self' https: blob:; base-uri 'none'; object-src 'none'; "
    "form-action 'self'; frame-ancestors 'self' https://huggingface.co"
)


class Payload(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


class Attachment(Payload):
    name: str
    data: str


class New(Payload):
    visibility: Visibility = "public"
    organizations: Organizations | None = None
    slug: str | None = None
    title: str
    markdown: str
    attachments: list[Attachment] = Field(default_factory=list, max_length=20)


class Change(Payload):
    visibility: Visibility | None = None
    organizations: Organizations | None = None
    slug: str | None = None
    ifRevision: int
    title: str | None = None
    markdown: str | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=20)
    remove: list[str] = Field(default_factory=list, max_length=20)


class Delete(Payload):
    ifRevision: int


class Preview(Payload):
    markdown: str = Field(max_length=524288)
    attachments: list[str] = Field(default_factory=list, max_length=20)


def create_app(root=None, base_url=None):
    space = bool(os.getenv("SPACE_ID"))
    if root is None:
        root = Path("/data") if space else Path(os.getenv("GIST_ROOT", ".data"))
    aliases = ()
    if space and not base_url:
        # Custom domains are listed alongside the registered OAuth host.
        hosts = [
            host.strip().lower()
            for host in os.getenv("SPACE_HOST", "").split(",")
            if host.strip()
        ]
        if not hosts:
            raise RuntimeError("SPACE_HOST is required")
        host = next((h for h in hosts if h.endswith(".hf.space")), hosts[0])
        base_url = "https://" + host
        aliases = tuple("https://" + h for h in hosts if h != host)
    elif not base_url:
        base_url = os.getenv("GIST_URL", "http://localhost:7860").rstrip("/")
    if space and not root.is_dir():
        raise RuntimeError("Mount a writable private bucket at /data.")
    root.mkdir(exist_ok=True, parents=True)
    store = Store(root, base_url, aliases=aliases)
    views = Views(root, store)
    hub = Hub()

    @asynccontextmanager
    async def lifespan(app):
        stop = asyncio.Event()

        async def save():
            while not stop.is_set():
                try:
                    await asyncio.wait_for(stop.wait(), timeout=60)
                except TimeoutError:
                    await asyncio.to_thread(views.flush)

        task = asyncio.create_task(save())
        try:
            yield
        finally:
            stop.set()
            await task
            await hub.close()
            await asyncio.to_thread(views.flush)

    app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(GZipMiddleware, minimum_size=1200)

    async def guarded_request(request, call_next):
        if request.url.path.startswith("/api/") and request.method in {
            "POST",
            "PATCH",
            "DELETE",
        }:
            try:
                request.state.author = await auth.required(request)
            except HTTPException as exc:
                return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
            # The Space proxy and Uvicorn enforce HTTP framing. Reject chunked
            # API writes; MCP independently limits its input while streaming.
            length = request.headers.get("content-length", "")
            if not length.isdigit() or len(length) > 10 or int(length) > BODY_LIMIT:
                return JSONResponse(
                    {"detail": "Provide Content-Length up to 24 MiB."}, status_code=413
                )
        return await call_next(request)

    @app.middleware("http")
    async def policy(request, call_next):
        response = await guarded_request(request, call_next)
        h = response.headers
        if request.url.path.startswith(("/oauth/consent", "/oauth/device")):
            # Approval is top-level only. A successful POST redirects to loopback.
            h["Content-Security-Policy"] = (
                CSP.split("form-action")[0] + "frame-ancestors 'none'"
            )
            h["Referrer-Policy"] = "same-origin"
        else:
            h["Content-Security-Policy"] = CSP
            h["Referrer-Policy"] = "no-referrer"
        h["X-Content-Type-Options"] = "nosniff"
        h["X-Robots-Tag"] = "noindex, nofollow"
        path = request.url.path
        if path.startswith("/static/") and response.status_code in {200, 206, 304}:
            h["Cache-Control"] = (
                "public, max-age=31536000, immutable"
                if path.startswith(ASSET_PREFIX + "/")
                else "public, max-age=60"
            )
        else:
            h.setdefault("Cache-Control", "private, no-store")
        return response

    # Session middleware must run before the body-size/auth guard.
    auth = Auth(app, base_url, multi_host=bool(aliases))
    app.state.auth = auth
    static = StaticFiles(directory=STATIC)
    app.mount(ASSET_PREFIX, static, name="assets")
    app.mount("/static", static, name="static")
    app.add_api_route("/api/hub", hub.load, methods=["GET"])

    def page(request, template, viewer: Viewer | None, status=200, **context):
        return TEMPLATES.TemplateResponse(
            request=request,
            name=template + ".html",
            context={
                "viewer": viewer.name if viewer else None,
                "owner": viewer.name if viewer and viewer.publisher else None,
                "base_url": base_url,
                "status": status,
                **context,
            },
            status_code=status,
        )

    agents = AgentOAuth(app, auth, page)
    mcp = build_mcp(store, agents.bearer, views.stats)
    for path in ("/mcp", "/mcp/"):
        app.router.routes.append(Route(path, mcp, methods=["GET", "POST", "DELETE"]))

    @app.exception_handler(HTTPError)
    async def error(request, exc):
        if request.url.path.startswith(("/api/", "/mcp", "/logout")):
            return JSONResponse({"detail": exc.detail}, status_code=exc.status_code)
        return page(
            request,
            "error",
            auth.session_viewer(request),
            status=exc.status_code,
            detail=exc.detail,
        )

    @app.exception_handler(RequestValidationError)
    async def validation(request, exc):
        first = exc.errors()[0]
        return await error(
            request,
            HTTPException(422, f"{'.'.join(map(str, first['loc']))}: {first['msg']}"),
        )

    async def author(request: Request):
        if request.method == "GET":
            return await auth.required(request)
        return request.state.author

    Author = Annotated[str, Depends(author)]
    Visitor = Annotated[Viewer | None, Depends(auth.optional)]

    def dashboard(owner):
        return [
            {**row, "views": views.totals(row["id"])["views"]}
            for row in store.list(owner)
        ]

    @lru_cache(maxsize=1)
    def example():
        return render((HERE / "templates/example.md").read_text(), {})

    @app.get("/")
    def home(request: Request, viewer: Visitor):
        return page(
            request,
            "home",
            viewer,
            items=dashboard(viewer.name) if viewer and viewer.publisher else [],
            example_html=example(),
        )

    @app.get("/new")
    def new(request: Request, viewer: Visitor):
        if not viewer:
            return RedirectResponse("/login?target=/new")
        viewer.require_publisher()
        return page(request, "editor", viewer, doc=None)

    @app.get("/g/{id}/edit")
    def edit(request: Request, id: str, viewer: Visitor):
        if not viewer:
            return RedirectResponse(f"/login?target=/g/{id}/edit")
        owner = viewer.require_publisher()
        doc = store.get(id, viewer=viewer)
        if owner != doc["owner"]:
            raise HTTPException(403, "Only the author can edit this gist.")
        return page(request, "editor", viewer, doc=doc)

    @app.get("/api/dataset")
    def dataset_rows(
        dataset: str,
        config: str | None = None,
        split: str | None = None,
        offset: int = 0,
    ):
        # Browser previews are deliberately smaller than the typed MCP tool.
        try:
            query = DatasetQuery(
                dataset=dataset, config=config, split=split, offset=offset
            )
        except ValueError:
            raise HTTPException(422, "Invalid dataset preview request.") from None
        return query.fetch()

    @app.get("/api/gists")
    def listing(owner: Author):
        return {"items": dashboard(owner)}

    @app.post("/api/gists", status_code=201)
    def create(data: New, owner: Author):
        return store.create(
            owner, **data.model_dump(exclude_none=True, exclude_unset=True)
        )

    async def resource(request, lookup, *args):
        # These responses don't personalize public data. Only send a supplied
        # bearer to HF if the resource actually requires authentication.
        if "authorization" in request.headers:
            try:
                return await asyncio.to_thread(lookup, *args)
            except HTTPException as exc:
                if exc.status_code != 401:
                    raise
        viewer = await auth.optional(request)
        return await asyncio.to_thread(lookup, *args, viewer=viewer)

    @app.get("/api/gists/{id}")
    async def get(request: Request, id: str, revision: int | None = None):
        return await resource(request, store.get, id, revision)

    @app.patch("/api/gists/{id}")
    def update(id: str, data: Change, owner: Author):
        return store.update(
            owner,
            id,
            data.ifRevision,
            **data.model_dump(exclude={"ifRevision"}, exclude_none=True),
        )

    @app.delete("/api/gists/{id}")
    def delete(id: str, data: Delete, owner: Author):
        store.delete(owner, id, data.ifRevision)
        return {"ok": True}

    @app.get("/api/gists/{id}/stats")
    def stats(id: str, owner: Author):
        return views.stats(owner, id)

    @app.post("/api/preview")
    def preview(data: Preview, owner: Author):
        return {
            "html": render(data.markdown, {name: name for name in data.attachments})
        }

    # Cache only immutable render output; authorize before every cache lookup.
    @cached(
        LRUCache(maxsize=64), key=lambda doc: (doc["id"], doc["revision"]), lock=Lock()
    )
    def rendered(doc):
        files = {a["name"]: a["url"].removeprefix(base_url) for a in doc["attachments"]}
        return render(doc["markdown"], files)

    # Register the .md routes first (inner decorator) so the suffix is not part of the ID, slug or revision.
    @app.api_route("/g/{id}", methods=["GET", "HEAD"])
    @app.api_route("/g/{id}.md", methods=["GET", "HEAD"])
    def reader(request: Request, id: str, viewer: Visitor):
        return read(request, id, viewer, None)

    @app.api_route("/g/{id}/r/{revision}", methods=["GET", "HEAD"])
    @app.api_route("/g/{id}/r/{revision}.md", methods=["GET", "HEAD"])
    def revision(request: Request, id: str, revision: int, viewer: Visitor):
        return read(request, id, viewer, revision)

    @app.api_route("/@{author}/{slug}", methods=["GET", "HEAD"])
    @app.api_route("/@{author}/{slug}.md", methods=["GET", "HEAD"])
    def permalink(request: Request, author: str, slug: str, viewer: Visitor):
        return read(request, store.resolve(author, slug), viewer, None)

    @app.api_route("/@{author}/{slug}/r/{revision}", methods=["GET", "HEAD"])
    @app.api_route("/@{author}/{slug}/r/{revision}.md", methods=["GET", "HEAD"])
    def pinned(
        request: Request, author: str, slug: str, revision: int, viewer: Visitor
    ):
        return read(request, store.resolve(author, slug), viewer, revision)

    def read(request, id, viewer, revision):
        try:
            doc = store.get(id, revision, viewer=viewer)
        except HTTPException as exc:
            return login_or_raise(request, exc, raw=request.url.path.endswith(".md"))
        name = viewer.name if viewer else None
        if request.url.path.endswith(".md"):
            return Response(doc["markdown"], media_type="text/markdown")
        response = page(
            request,
            "reader",
            viewer,
            doc=doc,
            html=rendered(doc),
            historical=revision is not None,
            latest_revision=store.get(id, viewer=viewer)["revision"]
            if revision is not None
            else doc["revision"],
            views=views.totals(id)["views"]
            if viewer and viewer.publisher and doc["owner"] == name
            else None,
        )
        if request.method == "GET":
            views.visit(doc, name, request.headers)
        return response

    def login_or_raise(request, exc, *, raw=False):
        if (
            exc.status_code != 401
            or request.method != "GET"
            or "authorization" in request.headers
            or (raw and "text/html" not in request.headers.get("accept", ""))
        ):
            raise exc
        return RedirectResponse("/login?target=" + request.url.path)

    @app.get("/g/{id}/r/{revision}/files/{name}")
    async def attachment(request: Request, id: str, revision: int, name: str):
        try:
            body, mime = await resource(request, store.file, id, revision, name)
        except HTTPException as exc:
            return login_or_raise(request, exc, raw=True)
        disposition = "inline" if mime.startswith("image/") else "attachment"
        return Response(
            body,
            media_type=mime,
            headers={
                "Content-Disposition": f'{disposition}; filename="{name}"',
            },
        )

    @app.api_route("/g/{id}/r/{revision}/card.png", methods=["GET", "HEAD"])
    async def card(request: Request, id: str, revision: int):
        doc = await resource(request, store.get, id, revision)
        return Response(
            await asyncio.to_thread(social_card, doc["title"], doc["owner"], revision),
            media_type="image/png",
        )

    return app
