"""The web app: the list of documents with the upload form, the editor (preview + chat), and the editor's API.

Requests that change anything are accepted only from the editor's own pages: their Origin must be this server as
the browser reached it (compared with the Host header, so an SSH tunnel on another port works too). The preview
frame is an origin of its own (`Origin: null`) and is refused.
"""

import asyncio
import json
import mimetypes
import posixpath
from contextlib import asynccontextmanager
from pathlib import Path
from urllib.parse import quote, urlsplit

from fastapi import FastAPI, File, Form, Request, UploadFile, WebSocket
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse, Response, StreamingResponse
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates

from html_ppt_editor import bundle, files, htmldoc, preview, scripted, textcodec
from html_ppt_editor.agent import DEFAULT_MODEL, MODELS, Agent, AgentError, Bus
from html_ppt_editor.store import Busy, NotFound, Store, StoreError

HERE = Path(__file__).parent
# every answer says nosniff, so a script or a style must come as one: on Windows these types are read from the registry,
# where another program may have changed them
for _mime, _ext in (
    ("text/javascript", ".js"),
    ("text/javascript", ".mjs"),
    ("text/css", ".css"),
    ("image/svg+xml", ".svg"),
):
    mimetypes.add_type(_mime, _ext)
SAFE_METHODS = ("GET", "HEAD", "OPTIONS")
LOOPBACK = frozenset({"127.0.0.1", "localhost", "::1"})
HEARTBEAT = 15.0
REPORT_MAX = 20


def _host_name(request: Request | WebSocket) -> str:
    host = request.headers.get("host", "")
    if host.startswith("["):  # [::1]:8000
        return host[1:].split("]", 1)[0].lower()
    return host.rsplit(":", 1)[0].lower() if host.count(":") == 1 else host.lower()


def _same_origin(request: Request | WebSocket) -> bool:
    origin = request.headers.get("origin")
    host = request.headers.get("host", "")
    if origin is None:  # browsers send Origin with every POST; without it, accept only a same-origin fetch
        return request.headers.get("sec-fetch-site") == "same-origin"
    parts = urlsplit(origin)
    return origin != "null" and parts.scheme in ("http", "https") and parts.netloc == host


def create_app(
    data: Path,
    client_factory=None,
    node: str | None = None,
    budget_usd: float = 3.0,
    check_wait: float | None = None,
    allowed_hosts: frozenset[str] | None = LOOPBACK,
    ask_key: bool = False,
    terminal: bool | dict = False,
) -> FastAPI:
    """allowed_hosts: the names this server may be reached by (the Host header); None accepts any. Refusing other
    names keeps a web page that points its own domain at 127.0.0.1 (DNS rebinding) from using the editor.
    ask_key: Claude is called with the API key each person puts in on the page, also when this server has its own.
    terminal: the side panel shows Claude Code itself instead of the editor's chat (terminal.py; a dict: its options)."""
    store = Store(data)
    store.recover()
    bus = Bus()
    kw = {"check_wait": check_wait} if check_wait is not None else {}
    agent = Agent(
        store, bus, node=node, client_factory=client_factory, budget_usd=budget_usd, ask_key=ask_key, **kw
    )
    term = None
    if terminal:
        from html_ppt_editor.terminal import Terminal

        term = Terminal(agent, **(terminal if isinstance(terminal, dict) else {}))

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        yield
        if term:
            await term.close()

    app = FastAPI(
        title="HTML 대화형 편집기", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan
    )
    app.state.store, app.state.agent, app.state.bus = store, agent, bus
    templates = Jinja2Templates(directory=str(HERE / "templates"))
    app.mount("/static", StaticFiles(directory=str(HERE / "static")), name="static")

    @app.middleware("http")
    async def guard(request: Request, call_next):
        if allowed_hosts is not None and _host_name(request) not in allowed_hosts:
            return JSONResponse(
                {
                    "error": f"이 서버는 {', '.join(sorted(allowed_hosts))} 로만 열 수 있습니다(--allow-host 로 이름을 더할 수 있습니다)."
                },
                status_code=400,
            )
        if request.method not in SAFE_METHODS and not _same_origin(request):
            return JSONResponse({"error": "이 편집기 화면에서 온 요청만 받습니다."}, status_code=403)
        response = await call_next(request)
        response.headers.setdefault("X-Content-Type-Options", "nosniff")
        return response

    def fail(message: str, status: int = 400) -> JSONResponse:
        return JSONResponse({"error": message}, status_code=status)

    def refused(status: int):
        async def handler(request: Request, exc: Exception):
            return fail(str(exc), status)

        return handler

    # what the engine, the store and the agent refuse, as the page is told (the most specific class wins)
    for kind, status in (
        (NotFound, 404),
        (htmldoc.StaleError, 409),  # the document changed under the edit
        (Busy, 409),  # a Claude turn is running
        (htmldoc.DocError, 400),
        (files.UploadError, 400),
        (StoreError, 400),
        (AgentError, 400),
    ):
        app.add_exception_handler(kind, refused(status))

    def beside(meta: dict, name: str) -> str:
        """The path of a file in the document's own folder."""
        return posixpath.join(posixpath.dirname(meta["main"]), name)

    def state(doc_id: str) -> dict:
        meta = store.get(doc_id)
        text = store.current(doc_id, meta)
        file_set = None
        if meta["kind"] == "zip":
            root = store.files_dir(doc_id)
            file_set = {p.relative_to(root).as_posix() for p in root.rglob("*") if p.is_file()}
        if meta.get("bundle"):
            file_set = (file_set or set()) | {beside(meta, uuid) for uuid in meta["bundle"]["parts"]}
        return {
            "id": doc_id, "name": meta["name"], "kind": meta["kind"], "main": meta["main"],
            "encoding": textcodec.label(meta["encoding"], meta["bom"]), "status": meta["status"],
            "model": meta.get("model") or DEFAULT_MODEL, "models": list(MODELS), "turn": meta["turn"],
            "cost_usd": meta.get("cost_usd") or 0.0, "v": store.version(meta), "can": store.can(meta),
            "steps": len(meta["hist"]) - 1, "chars": len(text),
            "missing": files.missing_assets(text, meta["main"], file_set),
            "frame": f"/docs/{doc_id}/view/{quote(meta['main'])}", "ask_key": agent.ask_key,
            "pages": files.html_pages(file_set) if meta["kind"] == "zip" and file_set else [],
            "terminal": term is not None, "sealed": not meta.get("bundle") and bundle.packed(text),
        }  # fmt: skip

    # ── pages ──
    def home(request: Request, error: str = "", status: int = 200):
        return templates.TemplateResponse(
            request,
            "index.html",
            {"docs": store.listing(), "error": error, "files": files},
            status_code=status,
        )

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request, error: str = ""):
        return home(request, error)

    @app.post("/docs")
    async def upload(request: Request, file: UploadFile = File(...)):
        data = await file.read(files.ZIP_MAX + 1)
        wants_json = "application/json" in request.headers.get("accept", "")  # the page's drop, not its form
        try:
            up = files.read_upload(file.filename or "", data)
        except files.UploadError as e:
            if wants_json:
                raise
            return home(request, str(e), 400)
        meta = store.create(
            name=up.name, kind=up.kind, main=up.main, encoding=up.encoding, bom=up.bom, text=up.text,
            original=up.original, files=up.files, bundle=up.bundle, model=DEFAULT_MODEL,
        )  # fmt: skip
        if wants_json:
            return {"id": meta["id"], "url": f"/docs/{meta['id']}"}
        return RedirectResponse(f"/docs/{meta['id']}", status_code=303)

    @app.get("/docs/{doc_id}", response_class=HTMLResponse)
    def editor(request: Request, doc_id: str):
        return templates.TemplateResponse(
            request, "editor.html", {"s": state(doc_id), "events": store.events(doc_id)}
        )

    @app.get("/docs/{doc_id}/state")
    def get_state(doc_id: str):
        return state(doc_id)

    # ── the preview frame, the zip's files and those packed in the document ──
    @app.get("/docs/{doc_id}/view/{path:path}")
    def view(doc_id: str, path: str):
        meta = store.get(doc_id)
        headers = {"Content-Security-Policy": preview.FRAME_CSP, "Cache-Control": "no-store"}
        if path == meta["main"]:
            body = preview.frame_html(
                doc_id, store.current(doc_id, meta), store.version(meta), meta.get("view"),
                meta.get("bundle"), store.parts_dir(doc_id),
            )  # fmt: skip
            return HTMLResponse(body, headers=headers)
        packed = (meta.get("bundle") or {}).get("parts") or {}
        uuid = posixpath.basename(path)
        if uuid in packed and path == beside(meta, uuid):
            return Response((store.parts_dir(doc_id) / uuid).read_bytes(), media_type=packed[uuid], headers=headers)
        if meta["kind"] != "zip":
            return Response(status_code=404, headers=headers)
        headers["Content-Security-Policy"] = preview.INNER_CSP
        clean = posixpath.normpath(path)
        root = store.files_dir(doc_id).resolve()
        target = (root / clean).resolve()
        if clean.startswith("..") or not target.is_relative_to(root) or not target.is_file():
            return Response(status_code=404, headers=headers)
        page = (meta.get("pages") or {}).get(clean)
        if page:  # another page of the zip, shown in a frame of this one: as it has been edited
            body = files.page_bytes(page, store.current(doc_id, page), target)
            return Response(body, media_type="text/html", headers=headers)
        mime = mimetypes.guess_type(target.name)[0] or "application/octet-stream"
        return Response(target.read_bytes(), media_type=mime, headers=headers)

    @app.post("/docs/{doc_id}/page")
    async def open_page(doc_id: str, request: Request):
        """Edit another HTML file of the zip (the editor page loads again with it)."""
        path = (await request.json()).get("path")
        if not isinstance(path, str) or path not in state(doc_id)["pages"]:
            return fail("zip 안에 그 HTML 파일이 없습니다.", 404)

        def read(data: bytes):
            page = files.read_page(path, data)
            return page.text, {"encoding": page.encoding, "bom": page.bom}, page.bundle

        was = store.get(doc_id)["main"]
        meta = store.turn_page(doc_id, path, read)
        if meta["main"] != was:
            agent.log(doc_id, {"type": "note", "text": f"편집하는 파일을 바꿨습니다: {path}"})
        return {"main": meta["main"]}

    # ── changes by hand ──
    def human_change(doc_id: str, change) -> tuple[dict, bool]:
        """Commit change(text) -> (new text, what was done) as the person's → (meta, changed?). What the engine
        refuses is raised and answered by the table above."""
        meta, said, changed = store.commit(doc_id, change, "user")
        if changed:
            agent.log(doc_id, {"type": "edit", "by": "사람", "what": " · ".join(said)})
            agent.log_version(doc_id, meta, "user")
        return meta, changed

    def picking_change(doc_id: str, edit) -> tuple[dict, bool, object]:
        """A change whose engine call also says which element to pick afterwards:
        edit(text) -> (new text, what was done, the element to pick) → (meta, changed?, the element to pick)."""
        got: dict = {}

        def change(text: str):
            out, did, got["select"] = edit(text)
            return out, [did] if did else []

        meta, changed = human_change(doc_id, change)
        return meta, changed, got.get("select")

    def keep_file(doc_id: str, file_path: str | None, data: bytes) -> None:
        """A picture put in by hand, next to a zip's document — written under the lock, with the version that uses it."""
        if file_path:
            target = store.files_dir(doc_id) / file_path
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)

    # ── the same element in the current version (the preview may be drawn from an older one) ──
    @app.get("/docs/{doc_id}/locate")
    def locate(doc_id: str, v: int, k: int, key: str):
        meta = store.get(doc_id)
        if not store.has_version(meta, v):
            return {"found": False}
        try:
            old = store.version_text(doc_id, v)
        except OSError:
            return {"found": False}
        now = store.current(doc_id, meta)
        try:
            got = htmldoc.map_element(old, now, k, key)
        except RecursionError:  # (a guard: never an error page for a click)
            got = None
        if got is None:
            return {"found": False, "v": store.version(meta)}
        return {"found": True, "k": got[0], "key": got[1], "v": store.version(meta)}

    # ── the HTML tab ──
    @app.get("/docs/{doc_id}/source")
    def get_source(doc_id: str, k: int | None = None, key: str = ""):
        meta = store.get(doc_id)
        text = store.current(doc_id, meta)
        lines = htmldoc.element_lines(text, k, key) if k is not None and key else None
        return {"v": store.version(meta), "text": htmldoc.source_view(text), "lines": lines}

    @app.post("/docs/{doc_id}/source")
    async def put_source(doc_id: str, request: Request):
        body = await request.json()
        base, new_text, force = body.get("base"), body.get("text"), bool(body.get("force"))
        if not isinstance(base, int) or not isinstance(new_text, str):
            return fail("소스가 올바르지 않습니다.")
        if len(new_text) > files.HTML_MAX:
            return fail("소스가 너무 깁니다.")
        warned: dict = {}

        def change(text: str):
            meta = store.get(doc_id)
            if store.version(meta) != base:
                raise htmldoc.StaleError(
                    "그 사이 문서가 바뀌었습니다 — HTML 탭을 다시 열어 주세요(고친 것은 복사해 두세요)."
                )
            out, said = htmldoc.apply_source(text, new_text)
            worse = htmldoc.structure_problems(out) - htmldoc.structure_problems(text)
            if worse and not force:
                warned["text"] = "태그의 짝이 맞지 않게 됩니다: " + ", ".join(list(worse)[:4])
                return text, []
            return out, ["HTML 소스에서 " + ", ".join(said)[:200]] if said else []

        meta, changed = human_change(doc_id, change)
        if warned:
            return JSONResponse({"warn": warned["text"]}, status_code=409)
        return {"changed": changed, "v": store.version(meta)}

    @app.post("/docs/{doc_id}/patch")
    async def patch_fragment(doc_id: str, request: Request):
        body = await request.json()
        n, old, new = body.get("n"), body.get("old"), body.get("new")
        if not isinstance(n, int) or not isinstance(old, str) or not isinstance(new, str):
            return fail("고친 글이 올바르지 않습니다.")

        def change(text: str):
            out = htmldoc.patch_fragment(text, n, old, new)
            if out == text:
                return text, []
            frag = htmldoc.locate(text, n, old)  # (found by its content if the document changed meanwhile)
            after = out[frag.inner : frag.inner_end + len(out) - len(text)]
            was, now = htmldoc.plain(old, 50), htmldoc.plain(after, 50)
            return out, [f"<{frag.tag}> '{was}' → '{now}'" + (" (꾸밈만 바뀜)" if was == now else "")]

        meta, changed = human_change(doc_id, change)
        result = {"changed": changed, "v": store.version(meta)}
        k = body.get("k")
        if isinstance(k, int) and changed:  # the picked element (typed into): same place, new fingerprint
            found = htmldoc.elements(store.current(doc_id, meta))
            if 0 <= k < len(found):
                result["picked_key"] = found[k].key
        return result

    # ── typing in the preview: a block saved by its element number, and Enter splitting it ──
    def written(w: htmldoc.Written) -> dict:
        return {
            "k": w.k,
            "key": w.key,
            "src": w.src,
            "shift_from": w.shift_from,
            "shift": w.shift,
            "inner": [{"k": k, "key": key, "tag": tag} for k, key, tag in w.inner],
            "outer": [{"k": k, "key": key, "tag": tag} for k, key, tag in w.outer],
        }

    ALIGN_SAID = {"left": "왼쪽", "center": "가운데", "right": "오른쪽", "justify": "양쪽", "": "기본"}

    @app.post("/docs/{doc_id}/block")
    async def type_block(doc_id: str, request: Request):
        body = await request.json()
        k, key, new = body.get("k"), body.get("key"), body.get("new")
        align, tag = body.get("align"), body.get("tag")
        if not isinstance(k, int) or not isinstance(key, str) or not isinstance(new, str):
            return fail("고친 글이 올바르지 않습니다.")
        if align is not None and not isinstance(align, str) or tag is not None and not isinstance(tag, str):
            return fail("서식이 올바르지 않습니다.")
        got: dict = {}

        def change(text: str):
            got["prev"] = store.version(store.get(doc_id))
            e = htmldoc.locate_element(text, k, key)
            out, w = htmldoc.patch_block(text, k, key, new, align, tag or None)
            got["w"] = w
            if out == text:
                return text, []
            node = htmldoc.parse(text)[e.node]
            old = text[node.open_end : node.close_start]
            was, now_ = htmldoc.plain(old, 50), htmldoc.plain(w.src, 50)
            parts = []
            if was != now_:
                parts.append(f"'{was}' → '{now_}'")
            elif old != w.src:
                parts.append("꾸밈만 바뀜")
            if align is not None and align in ALIGN_SAID:
                parts.append(f"정렬 {ALIGN_SAID[align]}")
            if tag and tag != e.tag:
                parts.append(f"문단 형식 <{tag}>")
            return out, [f"<{e.tag}> " + ", ".join(parts or ["꾸밈만 바뀜"])]

        meta, changed = human_change(doc_id, change)
        return {"changed": changed, "v": store.version(meta), "prev": got["prev"], "block": written(got["w"])}

    @app.post("/docs/{doc_id}/split")
    async def split(doc_id: str, request: Request):
        body = await request.json()
        k, key, head, tail = body.get("k"), body.get("key"), body.get("head"), body.get("tail")
        if (
            not isinstance(k, int)
            or not isinstance(key, str)
            or not isinstance(head, str)
            or not isinstance(tail, str)
        ):
            return fail("나눌 글이 올바르지 않습니다.")
        got: dict = {}

        def change(text: str):
            got["prev"] = store.version(store.get(doc_id))
            e = htmldoc.locate_element(text, k, key)
            out, h, t = htmldoc.split_block(text, k, key, head, tail, bool(body.get("as_p")))
            got["h"], got["t"] = h, t
            return out, [f"<{e.tag}> 문단 나눔: '{htmldoc.plain(h.src, 30)}' | '{htmldoc.plain(t.src, 30)}'"]

        meta, _ = human_change(doc_id, change)
        return {
            "v": store.version(meta),
            "prev": got["prev"],
            "head": written(got["h"]),
            "tail": written(got["t"]),
        }

    @app.post("/docs/{doc_id}/join")
    async def join(doc_id: str, request: Request):
        body = await request.json()
        k, key, merged = body.get("k"), body.get("key"), body.get("merged")
        if not isinstance(k, int) or not isinstance(key, str) or not isinstance(merged, str):
            return fail("이을 글이 올바르지 않습니다.")
        got: dict = {}

        def change(text: str):
            got["prev"] = store.version(store.get(doc_id))
            e = htmldoc.locate_element(text, k, key)
            out, w = htmldoc.join_blocks(text, k, key, merged)
            got["w"] = w
            return out, [f"<{e.tag}> 앞 문단에 이음: '{htmldoc.plain(w.src, 40)}'"]

        meta, _ = human_change(doc_id, change)
        return {"v": store.version(meta), "prev": got["prev"], "block": written(got["w"])}

    # ── typing in text that is no block of its own: beside other things in a box, or made by the page's scripts ──
    @app.post("/docs/{doc_id}/run")
    async def type_run(doc_id: str, request: Request):
        body = await request.json()
        n, old, new = body.get("n"), body.get("old"), body.get("new")
        if not isinstance(n, int) or not isinstance(old, str) or not isinstance(new, str):
            return fail("고친 글이 올바르지 않습니다.")
        got: dict = {}

        def change(text: str):
            got["prev"] = store.version(store.get(doc_id))
            out, got["src"], got["w"] = htmldoc.patch_run(text, n, old, new)
            if out == text:
                return text, []
            was, now_ = htmldoc.plain(old, 50), htmldoc.plain(got["src"], 50)
            return out, ["꾸밈만 바뀜" if was == now_ else f"'{was}' → '{now_}'"]

        meta, changed = human_change(doc_id, change)
        return {
            "changed": changed, "v": store.version(meta), "prev": got["prev"], "src": got["src"],
            "block": written(got["w"]) if got["w"] else None,
        }  # fmt: skip

    def made_text(body: dict) -> dict:
        """What the page says of a clicked text that no element of the source holds."""
        near, k = body.get("near"), body.get("k")
        return {
            "shown": str(body.get("text") or ""),
            "near": [str(t)[:200] for t in near[:8]] if isinstance(near, list) else [],
            "k": k if isinstance(k, int) else None,
            "key": str(body.get("key") or ""),
        }

    @app.post("/docs/{doc_id}/made/find")
    async def find_made(doc_id: str, request: Request):
        body = await request.json()
        text = store.current(doc_id)
        await asyncio.to_thread(lambda: scripted.find(text, **made_text(body)))
        return {"found": True}

    @app.post("/docs/{doc_id}/made")
    async def type_made(doc_id: str, request: Request):
        body = await request.json()
        new = body.get("new")
        if not isinstance(new, str):
            return fail("고친 글이 올바르지 않습니다.")
        what, got = made_text(body), {}

        def change(text: str):
            got["prev"] = store.version(store.get(doc_id))
            out = scripted.write(text, scripted.find(text, **what), new)
            htmldoc.scripts_still_run(text, out, agent.node)
            return out, [f"스크립트가 만든 글: '{what['shown'][:50]}' → '{new[:50]}'"]

        meta, changed = human_change(doc_id, change)
        return {"changed": changed, "v": store.version(meta), "prev": got["prev"]}

    @app.post("/docs/{doc_id}/props")
    async def props(doc_id: str, request: Request):
        body = await request.json()
        k, key = body.get("k"), body.get("key")
        style, attrs, tag, link = (
            body.get("style") or {},
            body.get("attrs") or {},
            body.get("tag"),
            body.get("link"),
        )
        if (
            not isinstance(k, int)
            or not isinstance(key, str)
            or not isinstance(style, dict)
            or not isinstance(attrs, dict)
        ):
            return fail("속성이 올바르지 않습니다.")
        if not all(isinstance(v, str | None) for v in [*style.values(), *attrs.values(), tag, link]):
            return fail("속성 값이 올바르지 않습니다.")
        meta, changed, select = picking_change(
            doc_id, lambda text: htmldoc.set_props(text, k, key, style, attrs, tag or None, link)
        )
        return {"changed": changed, "v": store.version(meta), "select": select}

    @app.post("/docs/{doc_id}/insert")
    async def insert(doc_id: str, request: Request):
        body = await request.json()
        k, key, what = body.get("k"), body.get("key"), body.get("what")
        rows, cols = body.get("rows", 2), body.get("cols", 2)
        if not isinstance(k, int) or not isinstance(key, str) or what not in htmldoc.INSERTS:
            return fail("넣을 것이 올바르지 않습니다.")
        if not isinstance(rows, int) or not isinstance(cols, int):
            return fail("표의 행과 열은 수로 적어 주세요.")
        meta, _, select = picking_change(
            doc_id, lambda text: htmldoc.insert_after(text, k, key, what, rows, cols)
        )
        return {"v": store.version(meta), "select": select}

    @app.post("/docs/{doc_id}/table")
    async def table(doc_id: str, request: Request):
        body = await request.json()
        k, key, op = body.get("k"), body.get("key"), body.get("op")
        if not isinstance(k, int) or not isinstance(key, str) or op not in htmldoc.TABLE_OPS:
            return fail("표 연산이 올바르지 않습니다.")
        meta, _, select = picking_change(doc_id, lambda text: htmldoc.table_op(text, k, key, op))
        return {"v": store.version(meta), "select": select}

    @app.post("/docs/{doc_id}/element")
    async def element_op(doc_id: str, request: Request):
        body = await request.json()
        k, key, op = body.get("k"), body.get("key"), body.get("op")
        if not isinstance(k, int) or not isinstance(key, str) or op not in htmldoc.ELEMENT_OPS:
            return fail("요소 연산이 올바르지 않습니다.")
        meta, _, select = picking_change(doc_id, lambda text: htmldoc.apply_element(text, k, key, op))
        return {"v": store.version(meta), "select": select}

    @app.post("/docs/{doc_id}/image")
    async def swap_image(doc_id: str, k: int = Form(...), key: str = Form(...), file: UploadFile = File(...)):
        data = await file.read(files.IMAGE_MAX + 1)
        address, file_path = files.image_address(store.get(doc_id), data)

        def change(text: str):
            out, did = htmldoc.set_image_src(text, k, key, address)
            keep_file(doc_id, file_path, data)
            return out, [did]

        meta, _ = human_change(doc_id, change)
        return {"v": store.version(meta)}

    @app.post("/docs/{doc_id}/insert-image")
    async def insert_image(
        doc_id: str, k: int = Form(...), key: str = Form(...), file: UploadFile = File(...)
    ):
        data = await file.read(files.IMAGE_MAX + 1)
        address, file_path = files.image_address(store.get(doc_id), data)

        def edit(text: str):
            out = htmldoc.insert_image_after(text, k, key, address)
            keep_file(doc_id, file_path, data)
            return out

        meta, _, select = picking_change(doc_id, edit)
        return {"v": store.version(meta), "select": select}

    def move(doc_id: str, kind: str):
        meta = store.move(doc_id, kind)
        bus.publish(doc_id, store.events(doc_id)[-1])
        agent.log_version(doc_id, meta, kind)
        return {"v": store.version(meta), "can": store.can(meta)}

    @app.post("/docs/{doc_id}/undo")
    def undo(doc_id: str):
        return move(doc_id, "undo")

    @app.post("/docs/{doc_id}/redo")
    def redo(doc_id: str):
        return move(doc_id, "redo")

    @app.post("/docs/{doc_id}/stop")
    async def stop(doc_id: str):
        await agent.stop(doc_id)
        return {"status": store.get(doc_id)["status"]}

    @app.post("/docs/{doc_id}/delete")
    async def delete(doc_id: str):
        await asyncio.to_thread(agent.delete, doc_id)  # the document, and Claude's records of its conversations
        if term:
            await term.forget(doc_id)
        return {"deleted": doc_id}

    # ── chat ──
    @app.websocket("/docs/{doc_id}/terminal")
    async def terminal_page(socket: WebSocket, doc_id: str):
        # (the middleware above sees no web sockets: the same two checks, here)
        known = allowed_hosts is None or _host_name(socket) in allowed_hosts
        if term is None or not known or not _same_origin(socket):
            await socket.close(1008)
            return
        try:
            store.get(doc_id)
        except NotFound:
            await socket.close(1008)
            return
        await socket.accept()
        await term.page(socket, doc_id)

    @app.post("/docs/{doc_id}/send")
    async def send(doc_id: str, request: Request):
        if term:
            return fail("이 서버에서는 오른쪽 터미널의 Claude Code 에 요청합니다.")
        body = await request.json()
        picked = body.get("picked") if isinstance(body.get("picked"), dict) else None
        api_key = body.get("api_key") if isinstance(body.get("api_key"), str) else None
        event = await agent.send(
            doc_id, str(body.get("text") or ""), model=body.get("model"), picked=picked, api_key=api_key
        )
        return {"event": event}

    @app.post("/docs/{doc_id}/report")
    async def report(doc_id: str, request: Request):
        """What the preview saw when it drew a version (sent on by the editor page): errors, failed files, and where
        the person was (scroll, the page's own saved settings) so the next redraw returns there."""
        body = await request.json()
        meta = store.get(doc_id)
        changes: dict = {}
        if body.get("v") == store.version(meta):
            changes["check"] = {
                "v": body["v"],
                "errors": [str(e)[:200] for e in (body.get("errors") or [])[:REPORT_MAX]],
                "failed": [str(e)[:300] for e in (body.get("failed") or [])[:REPORT_MAX]],
                "overflow": [
                    {
                        k: int(o[k])
                        for k in ("n", "x", "y")
                        if isinstance(o.get(k), int) and 0 <= o[k] < 100000
                    }
                    for o in (body.get("overflow") or [])[:60]
                    if isinstance(o, dict) and isinstance(o.get("n"), int) and 0 < o["n"] < 100000
                ],
                "unmeasured": [
                    n for n in (body.get("unmeasured") or [])[:200] if isinstance(n, int) and 0 < n < 100000
                ],
            }
        view_state = body.get("view")
        if isinstance(view_state, dict) and len(json.dumps(view_state)) < 200_000:
            changes["view"] = view_state
        if changes:
            store.patch(doc_id, **changes)
        return {"ok": True}

    @app.get("/docs/{doc_id}/events")
    async def events(doc_id: str, request: Request, after: int = 0, once: int = 0):
        store.get(doc_id)
        if once:
            return {"events": store.events(doc_id, after=after), "state": state(doc_id)}
        queue = bus.subscribe(doc_id)

        async def stream():
            try:
                last = after
                for event in store.events(doc_id, after=after):
                    last = event["n"]
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
                yield f"data: {json.dumps({'type': 'state', **state(doc_id)}, ensure_ascii=False)}\n\n"
                while True:
                    try:
                        event = await asyncio.wait_for(queue.get(), timeout=HEARTBEAT)
                    except TimeoutError:
                        if await request.is_disconnected():
                            return
                        yield ": keep-alive\n\n"
                        continue
                    if "n" in event:
                        if event["n"] <= last:
                            continue
                        last = event["n"]
                    yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
            finally:
                bus.unsubscribe(doc_id, queue)

        return StreamingResponse(
            stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-store", "X-Accel-Buffering": "no"},
        )

    @app.get("/docs/{doc_id}/download")
    def download(doc_id: str, v: int | None = None):
        meta = store.get(doc_id)
        text = (
            store.version_text(doc_id, v)
            if v is not None and store.has_version(meta, v)
            else store.current(doc_id, meta)
        )
        name, mime, data = files.download(meta, text, store.files_dir(doc_id), store.others(doc_id, meta))
        return Response(
            data,
            media_type=mime,
            headers={"Content-Disposition": files.content_disposition(name), "Cache-Control": "no-store"},
        )

    return app
