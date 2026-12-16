import codecs
import io
import re
import time
import zipfile
from pathlib import Path

import pytest
from claude_agent_sdk import AssistantMessage, ResultMessage, TextBlock
from fastapi.testclient import TestClient

from html_ppt_editor import htmldoc
from html_ppt_editor.web import create_app

FIX = Path(__file__).parent / "fixtures"
CARD = (FIX / "cardnews.html").read_bytes()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
BASE = "http://127.0.0.1:8000"
ORIGIN = {"Origin": BASE}


class OneReply:
    """Stands in for the Claude SDK client: answers one line, no edits."""

    def __init__(self, options, tools):
        pass

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        self.prompt = prompt

    async def interrupt(self):
        pass

    async def receive_response(self):
        yield AssistantMessage([TextBlock("카드는 5장입니다.")], "claude-sonnet-5-5")
        yield ResultMessage("success", 1, 1, False, 1, "sess-w", total_cost_usd=0.01)


@pytest.fixture
def client(tmp_path):
    app = create_app(tmp_path, client_factory=OneReply, node=None)
    with TestClient(app, base_url=BASE) as c:
        yield c


def _upload(client, name="cardnews.html", data=CARD, mime="text/html"):
    r = client.post(
        "/docs", files={"file": (name, data, mime)}, headers={**ORIGIN, "Accept": "application/json"}
    )
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _frag(src: str, text: str) -> int:
    return next(i for i, f in enumerate(htmldoc.fragments(src)) if src[f.inner : f.inner_end] == text)


def test_pages_and_state(client):
    assert "HTML 파일을 여기에 끌어다 놓거나" in client.get("/").text
    r = client.post(
        "/docs", files={"file": ("cardnews.html", CARD, "text/html")}, headers=ORIGIN, follow_redirects=False
    )
    assert r.status_code == 303
    doc = r.headers["location"].rsplit("/", 1)[1]
    page = client.get(f"/docs/{doc}").text
    assert f'src="/docs/{doc}/view/cardnews.html?v=0&amp;mode=edit"' in page and 'sandbox="allow-scripts' in page
    # the first preview is out of sight and out of reach (inert) until it is ready; the page shows it then
    assert re.search(r'<iframe class="frame"[^>]*data-frame inert>', page) and "data-frames-wait" in page
    state = client.get(f"/docs/{doc}/state").json()
    assert state["missing"] == ["img/night.jpg"] and state["v"] == 0 and state["encoding"] == "UTF-8"
    assert doc in client.get("/").text


def test_the_frame_is_sandboxed_and_stamped(client):
    doc = _upload(client)
    r = client.get(f"/docs/{doc}/view/cardnews.html")
    assert r.status_code == 200 and r.headers["content-security-policy"].startswith("sandbox allow-scripts")
    assert 'data-hpe-t="0"' in r.text and "window.__HPE__=" in r.text and "__HPE_ERRORS__" in r.text
    assert r.text.index("__HPE_ERRORS__") < r.text.index(
        "<title>"
    )  # the hook runs before the page's own scripts
    assert client.get(f"/docs/{doc}/view/other.html").status_code == 404


def test_a_documents_own_csp_meta_is_off_in_the_preview_only(client):
    # a page saved from a site may carry its own CSP: it would block the inline hook and bridge (the preview would
    # never be ready). Off in the preview copy; the download keeps it byte for byte.
    src = (
        '<!doctype html><html><head><meta charset="utf-8">'
        '<meta http-equiv="Content-Security-Policy" content="default-src \'self\' data:; script-src \'self\'">'
        "<title>CSP</title></head><body><h1>제목</h1><p>본문</p></body></html>"
    ).encode()
    doc = _upload(client, "csp.html", src)
    view = client.get(f"/docs/{doc}/view/csp.html")
    assert view.headers["content-security-policy"].startswith("sandbox allow-scripts")
    assert ' http-equiv="Content-Security-Policy"' not in view.text
    assert 'data-hpe-http-equiv="Content-Security-Policy"' in view.text and "window.__HPE__=" in view.text
    assert "__HPE_P__" in view.text  # (the page's window, kept where a document's own `parent` cannot hide it)
    assert client.get(f"/docs/{doc}/download").content == src


def test_hand_edit_undo_redo_and_download_bytes(client):
    doc = _upload(client)
    src = CARD.decode()
    n = _frag(src, "석 달 연속<br>늘었습니다")
    r = client.post(
        f"/docs/{doc}/patch",
        json={"n": n, "old": "석 달 연속<br>늘었습니다", "new": "석 달 연속<br>올랐습니다"},
        headers=ORIGIN,
    )
    assert r.json() == {"changed": True, "v": 1}
    edited = CARD.replace("석 달 연속<br>늘었습니다".encode(), "석 달 연속<br>올랐습니다".encode())
    got = client.get(f"/docs/{doc}/download")
    assert got.content == edited and "filename*=UTF-8''cardnews.html" in got.headers["content-disposition"]
    kinds = [e["type"] for e in client.get(f"/docs/{doc}/events?once=1").json()["events"]]
    assert kinds == ["edit", "version"]
    stale = client.post(
        f"/docs/{doc}/patch", json={"n": n, "old": "석 달 연속<br>늘었습니다", "new": "x"}, headers=ORIGIN
    )
    assert stale.status_code == 409
    assert client.post(f"/docs/{doc}/undo", headers=ORIGIN).json()["v"] == 0
    assert client.get(f"/docs/{doc}/download").content == CARD
    assert client.post(f"/docs/{doc}/redo", headers=ORIGIN).json()["v"] == 1
    assert client.get(f"/docs/{doc}/download").content == edited
    assert client.get(f"/docs/{doc}/download?v=0").content == CARD  # any version can be taken


def test_requests_from_elsewhere_are_refused_and_a_tunnel_host_is_fine(tmp_path):
    app = create_app(tmp_path, client_factory=OneReply, node=None)
    with TestClient(app, base_url="http://localhost:9000") as c:
        doc = c.post(
            "/docs",
            files={"file": ("a.html", CARD, "text/html")},
            headers={"Origin": "http://localhost:9000", "Accept": "application/json"},
        ).json()["id"]
        for headers in (
            {"Origin": "null"},
            {},
            {"Origin": "http://evil.example"},
            {"Origin": "http://localhost:8000"},
        ):
            assert c.post(f"/docs/{doc}/undo", headers=headers).status_code == 403
        assert (
            c.post(f"/docs/{doc}/undo", headers={"Sec-Fetch-Site": "same-origin"}).status_code == 400
        )  # allowed; nothing to undo
        assert c.post(f"/docs/{doc}/undo", headers={"Origin": "http://localhost:9000"}).status_code == 400


def test_bad_uploads_say_why(client):
    r = client.post("/docs", files={"file": ("notes.txt", b"hello", "text/plain")}, headers=ORIGIN)
    assert r.status_code == 400 and "올릴 수 있습니다" in r.text
    r = client.post(
        "/docs",
        files={"file": ("empty.html", b"", "text/html")},
        headers={**ORIGIN, "Accept": "application/json"},
    )
    assert r.status_code == 400 and r.json()["error"] == "빈 파일입니다."


def _zip(entries):
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return out.getvalue()


def test_zip_assets_are_served_sandboxed_and_come_back_in_the_zip(client):
    page = b'<html><body><h1>t</h1><img src="img/a.png" alt="a"><img src="../shared/logo.png"></body></html>'
    data = _zip(
        {"deck/index.html": page, "deck/img/a.png": PNG, "shared/logo.png": PNG + b"L", "notes.md": b"x"}
    )
    doc = _upload(client, "deck.zip", data, "application/zip")
    assert client.get(f"/docs/{doc}/state").json()["missing"] == []
    r = client.get(f"/docs/{doc}/view/deck/img/a.png")
    assert r.status_code == 200 and r.content == PNG and r.headers["content-type"] == "image/png"
    assert r.headers["content-security-policy"].startswith("sandbox")
    assert client.get(f"/docs/{doc}/view/shared/logo.png").content == PNG + b"L"
    for bad in ("../meta.json", "deck/../../meta.json", "..%2Fmeta.json", "deck/img/none.png"):
        assert client.get(f"/docs/{doc}/view/{bad}").status_code == 404
    got = zipfile.ZipFile(io.BytesIO(client.get(f"/docs/{doc}/download").content))
    assert sorted(got.namelist()) == ["deck/img/a.png", "deck/index.html", "notes.md", "shared/logo.png"]
    assert got.read("deck/index.html") == page


def test_picture_swap_in_a_single_html_and_in_a_zip(client):
    doc = _upload(client)
    src = CARD.decode()
    k, e = next(
        (k, e)
        for k, e in enumerate(htmldoc.elements(src))
        if e.tag == "img" and "night.jpg" in src[e.start : e.end]
    )
    r = client.post(
        f"/docs/{doc}/image",
        data={"k": str(k), "key": e.key},
        files={"file": ("p.png", PNG, "image/png")},
        headers=ORIGIN,
    )
    assert r.status_code == 200, r.text
    out = client.get(f"/docs/{doc}/download").content.decode()
    assert 'class="photo" src="data:image/png;base64,iVBOR' in out and "img/night.jpg" not in out
    k, e = next(
        (k, e)
        for k, e in enumerate(htmldoc.elements(out))
        if e.tag == "img" and 'class="photo"' in out[e.start : e.end]
    )
    bad = client.post(
        f"/docs/{doc}/image",
        data={"k": str(k), "key": e.key},
        files={"file": ("p.txt", b"text", "text/plain")},
        headers=ORIGIN,
    )
    assert (
        bad.status_code == 400 and "PNG" in bad.json()["error"]
    )  # the element is current: refused for being no picture

    page = b'<html><body><img src="img/a.png" alt="a"></body></html>'
    zdoc = _upload(client, "deck.zip", _zip({"index.html": page, "img/a.png": PNG}), "application/zip")
    e = htmldoc.elements(page.decode())[0]
    assert (
        client.post(
            f"/docs/{zdoc}/image",
            data={"k": "0", "key": e.key},
            files={"file": ("p.png", PNG + b"2", "image/png")},
            headers=ORIGIN,
        ).status_code
        == 200
    )
    got = zipfile.ZipFile(io.BytesIO(client.get(f"/docs/{zdoc}/download").content))
    new = next(n for n in got.namelist() if n.startswith("img/up-"))
    assert got.read(new) == PNG + b"2" and f'src="{new}"'.encode() in got.read("index.html")
    assert client.get(f"/docs/{zdoc}/view/{new}").content == PNG + b"2"


def test_element_ops_return_the_element_to_keep_selected(client):
    doc = _upload(client, "slides.html", (FIX / "slides.html").read_bytes())
    src = (FIX / "slides.html").read_text(encoding="utf-8")
    k, e = next(
        (k, e)
        for k, e in enumerate(htmldoc.elements(src))
        if e.tag == "section" and 'id="s3"' in src[e.start : e.end]
    )
    r = client.post(f"/docs/{doc}/element", json={"k": k, "key": e.key, "op": "up"}, headers=ORIGIN).json()
    assert r["v"] == 1 and r["select"] is not None
    now = client.get(f"/docs/{doc}/download").content.decode()
    assert now.index('id="s3"') < now.index('id="s2"')
    # the same element under an older number (a second 위로 before the preview was drawn again): found by its fingerprint
    again = client.post(
        f"/docs/{doc}/element", json={"k": k, "key": e.key, "op": "up"}, headers=ORIGIN
    ).json()
    assert again["v"] == 2
    now = client.get(f"/docs/{doc}/download").content.decode()
    assert now.index('id="s3"') < now.index('id="s1"')
    assert (
        client.post(
            f"/docs/{doc}/element", json={"k": k, "key": "0" * 12, "op": "up"}, headers=ORIGIN
        ).status_code
        == 409
    )  # an element the document does not have (any more)
    assert (
        client.post(
            f"/docs/{doc}/element", json={"k": k, "key": e.key, "op": "explode"}, headers=ORIGIN
        ).status_code
        == 400
    )


def test_two_documents_do_not_mix(client):
    a, b = _upload(client), _upload(client, "slides.html", (FIX / "slides.html").read_bytes())
    n = _frag(CARD.decode(), "읽어 주셔서<br>고맙습니다")
    client.post(
        f"/docs/{a}/patch", json={"n": n, "old": "읽어 주셔서<br>고맙습니다", "new": "끝"}, headers=ORIGIN
    )
    assert client.get(f"/docs/{b}/state").json()["v"] == 0
    assert client.get(f"/docs/{b}/events?once=1").json()["events"] == []
    assert client.get(f"/docs/{b}/download").content == (FIX / "slides.html").read_bytes()


def test_undo_while_claude_runs_is_refused(client):
    doc = _upload(client)
    store = client.app.state.store
    n = _frag(CARD.decode(), "읽어 주셔서<br>고맙습니다")
    client.post(
        f"/docs/{doc}/patch", json={"n": n, "old": "읽어 주셔서<br>고맙습니다", "new": "끝"}, headers=ORIGIN
    )
    store.patch(doc, status="running")
    r = client.post(f"/docs/{doc}/undo", headers=ORIGIN)
    assert r.status_code == 409 and "고치는 중" in r.json()["error"]
    assert client.post(f"/docs/{doc}/delete", headers=ORIGIN).status_code == 409


def test_report_keeps_only_the_current_versions_check_and_the_view(client):
    doc = _upload(client)
    client.post(f"/docs/{doc}/report", json={"v": 5, "errors": ["old"]}, headers=ORIGIN)
    assert client.app.state.store.get(doc)["check"] is None
    client.post(
        f"/docs/{doc}/report",
        json={
            "v": 0,
            "errors": ["TypeError: x"],
            "failed": ["img/night.jpg"],
            "unmeasured": [5, "x", 0, 6],
            "overflow": [{"n": 2, "y": 40, "x": 0}, {"n": "x", "y": -3}, "junk", {"n": 4, "y": 10**9}],
            "view": {"scroll": {"y": 300}, "storage": {"mode": "swipe"}},
        },
        headers=ORIGIN,
    )
    meta = client.app.state.store.get(doc)
    assert meta["check"] == {
        "v": 0,
        "errors": ["TypeError: x"],
        "failed": ["img/night.jpg"],
        "overflow": [{"n": 2, "y": 40, "x": 0}, {"n": 4}],
        "unmeasured": [5, 6],
    }
    page = client.get(f"/docs/{doc}/view/cardnews.html").text
    assert '"mode": "swipe"' in page  # the next redraw starts from it
    assert '"units": [' in page  # the cards are measured for overflow


def test_send_runs_a_turn_and_its_events_arrive(client):
    doc = _upload(client)
    r = client.post(
        f"/docs/{doc}/send", json={"text": "몇 장이야?", "model": "claude-haiku-5-5"}, headers=ORIGIN
    )
    assert r.status_code == 200 and r.json()["event"]["type"] == "user"
    for _ in range(100):
        events = client.get(f"/docs/{doc}/events?once=1").json()["events"]
        if events and events[-1]["type"] == "done":
            break
        time.sleep(0.05)
    assert [e["type"] for e in events] == ["user", "text", "done"]
    assert (
        events[1]["text"] == "카드는 5장입니다."
        and client.get(f"/docs/{doc}/state").json()["model"] == "claude-haiku-5-5"
    )
    assert client.post(f"/docs/{doc}/send", json={"text": ""}, headers=ORIGIN).status_code == 400
    client.app.state.store.patch(doc, status="running")
    assert client.post(f"/docs/{doc}/send", json={"text": "또"}, headers=ORIGIN).status_code == 409


def test_a_server_for_several_people_asks_each_request_for_an_api_key(tmp_path):
    key = "sk-ant-api03-" + "Zz09" * 12
    app = create_app(tmp_path, client_factory=OneReply, node=None, ask_key=True)
    with TestClient(app, base_url=BASE) as c:
        doc = _upload(c)
        assert c.get(f"/docs/{doc}/state").json()["ask_key"] is True
        page = c.get(f"/docs/{doc}").text
        assert "data-api-key" in page and "setup-token" not in page
        r = c.post(f"/docs/{doc}/send", json={"text": "몇 장이야?"}, headers=ORIGIN)
        assert r.status_code == 400 and "API 키를 넣어" in r.json()["error"]
        r = c.post(f"/docs/{doc}/send", json={"text": "몇 장이야?", "api_key": key}, headers=ORIGIN)
        assert r.status_code == 200
        for _ in range(100):
            events = c.get(f"/docs/{doc}/events?once=1").json()["events"]
            if events and events[-1]["type"] == "done":
                break
            time.sleep(0.05)
        assert [e["type"] for e in events] == ["user", "text", "done"] and key not in str(events)
    for path in tmp_path.rglob("*"):
        if path.is_file():
            assert key.encode() not in path.read_bytes(), path


def test_a_server_with_a_key_of_its_own_shows_no_key_field(client):
    doc = _upload(client)
    assert client.get(f"/docs/{doc}/state").json()["ask_key"] is False
    assert "data-api-key" not in client.get(f"/docs/{doc}").text


def test_scripts_and_styles_are_sent_as_what_they_are(client):
    for name, kind in (("app.js", "text/javascript"), ("style.css", "text/css")):  # (nosniff: else they do not run)
        assert client.get(f"/static/{name}").headers["content-type"].startswith(kind)


def test_a_hostile_file_name_is_escaped(client):
    doc = _upload(client, "</script><script>alert(1)</script>.html")
    page = client.get(f"/docs/{doc}").text
    assert "<script>alert(1)</script>" not in page


def test_delete(client):
    doc = _upload(client)
    assert client.post(f"/docs/{doc}/delete", headers=ORIGIN).json() == {"deleted": doc}
    assert client.get(f"/docs/{doc}/state").status_code == 404


def test_other_host_names_are_refused_even_for_reading(tmp_path):
    app = create_app(tmp_path, client_factory=OneReply, node=None)
    with TestClient(
        app, base_url="http://evil.example:8000"
    ) as c:  # a page that pointed its name at 127.0.0.1
        assert c.get("/").status_code == 400
        assert (
            c.post(
                "/docs",
                files={"file": ("a.html", CARD, "text/html")},
                headers={"Origin": "http://evil.example:8000"},
            ).status_code
            == 400
        )
    for base in ("http://localhost:9000", "http://[::1]:8000", "http://127.0.0.1"):
        with TestClient(app, base_url=base) as c:
            assert c.get("/").status_code == 200, base
    named = create_app(tmp_path, client_factory=OneReply, node=None, allowed_hosts=frozenset({"editor.lan"}))
    with TestClient(named, base_url="http://editor.lan:8000") as c:
        assert c.get("/").status_code == 200


def test_a_file_name_with_hash_space_and_korean_gets_a_working_preview(client):
    doc = _upload(client, "1월 #2 카드.html")
    frame = client.get(f"/docs/{doc}/state").json()["frame"]
    assert "#" not in frame and frame.endswith("1%EC%9B%94%20%232%20%EC%B9%B4%EB%93%9C.html")
    r = client.get(frame)
    assert r.status_code == 200 and 'data-hpe-t="0"' in r.text


def test_a_refused_or_undone_zip_picture_is_not_in_the_download(client):
    page = b'<html><body><img src="img/a.png" alt="a"></body></html>'
    doc = _upload(client, "deck.zip", _zip({"index.html": page, "img/a.png": PNG}), "application/zip")
    key = htmldoc.elements(page.decode())[0].key
    stale = client.post(
        f"/docs/{doc}/image",
        data={"k": "0", "key": "f" * 12},
        files={"file": ("p.png", PNG + b"x", "image/png")},
        headers=ORIGIN,
    )
    assert stale.status_code == 409
    store = client.app.state.store
    assert not list(store.files_dir(doc).rglob("up-*"))  # nothing written for a refused swap
    assert (
        client.post(
            f"/docs/{doc}/image",
            data={"k": "0", "key": key},
            files={"file": ("p.png", PNG + b"2", "image/png")},
            headers=ORIGIN,
        ).status_code
        == 200
    )

    def names():
        return sorted(zipfile.ZipFile(io.BytesIO(client.get(f"/docs/{doc}/download").content)).namelist())  # noqa: E731

    assert any(n.startswith("img/up-") for n in names())
    client.post(f"/docs/{doc}/undo", headers=ORIGIN)
    assert names() == ["img/a.png", "index.html"]  # undone: the new picture is not downloaded
    client.post(f"/docs/{doc}/redo", headers=ORIGIN)
    assert any(n.startswith("img/up-") for n in names())  # and back with redo


def test_insert_a_picture_after_the_picked_element_in_html_and_zip(client):
    src = (FIX / "slides.html").read_text(encoding="utf-8")
    doc = _upload(client, "slides.html", src.encode())
    k, e = next(
        (k, e)
        for k, e in enumerate(htmldoc.elements(src))
        if e.tag == "h2" and "아쉬운 점" in src[e.start : e.end]
    )
    r = client.post(
        f"/docs/{doc}/insert-image",
        data={"k": str(k), "key": e.key},
        files={"file": ("p.png", PNG, "image/png")},
        headers=ORIGIN,
    )
    assert r.status_code == 200 and r.json()["select"] is not None
    out = client.get(f"/docs/{doc}/download").content.decode()
    assert '<h2>아쉬운 점</h2>\n  <img src="data:image/png;base64,iVBOR' in out
    page = b"<html><body><h1>t</h1></body></html>"
    zdoc = _upload(client, "deck.zip", _zip({"index.html": page}), "application/zip")
    e = htmldoc.elements(page.decode())[0]
    assert (
        client.post(
            f"/docs/{zdoc}/insert-image",
            data={"k": "0", "key": e.key},
            files={"file": ("p.png", PNG + b"3", "image/png")},
            headers=ORIGIN,
        ).status_code
        == 200
    )
    got = zipfile.ZipFile(io.BytesIO(client.get(f"/docs/{zdoc}/download").content))
    new = next(n for n in got.namelist() if n.startswith("img/up-"))
    assert got.read(new) == PNG + b"3" and f'<h1>t</h1><img src="{new}"'.encode() in got.read("index.html")
    stale = client.post(
        f"/docs/{zdoc}/insert-image",
        data={"k": "0", "key": "f" * 12},
        files={"file": ("p.png", PNG + b"4", "image/png")},
        headers=ORIGIN,
    )
    assert stale.status_code == 409


def test_html_tab_source_edits_keep_every_other_byte_in_any_encoding(client):
    page = '<!doctype html>\r\n<html><head><meta charset="euc-kr"><title>한글</title></head>\r\n<body>\r\n<h1>제목입니다</h1>\r\n<p>둘째 줄 똠방각하</p>\r\n</body></html>\r\n'
    for name, raw in (("cp949.html", page.encode("cp949")), ("bom.html", codecs.BOM_UTF8 + page.encode())):
        doc = _upload(client, name, raw)
        got = client.get(f"/docs/{doc}/source").json()
        assert "\r" not in got["text"] and got["v"] == 0
        r = client.post(
            f"/docs/{doc}/source",
            json={"base": 0, "text": got["text"].replace("제목입니다", "새 제목")},
            headers=ORIGIN,
        )
        assert r.json() == {"changed": True, "v": 1}
        expect = page.replace("제목입니다", "새 제목")
        assert client.get(f"/docs/{doc}/download").content == (
            expect.encode("cp949") if name.startswith("cp949") else codecs.BOM_UTF8 + expect.encode()
        )
        same = client.post(
            f"/docs/{doc}/source",
            json={"base": 1, "text": client.get(f"/docs/{doc}/source").json()["text"]},
            headers=ORIGIN,
        )
        assert same.json() == {"changed": False, "v": 1}
        stale = client.post(f"/docs/{doc}/source", json={"base": 0, "text": "x"}, headers=ORIGIN)
        assert stale.status_code == 409
    events = client.get(f"/docs/{doc}/events?once=1").json()["events"]
    assert any(e["type"] == "edit" and "HTML 소스에서" in e["what"] for e in events)  # Claude hears of it


def test_html_tab_warns_when_tag_pairs_break_and_applies_when_confirmed(client):
    doc = _upload(client, "slides.html", (FIX / "slides.html").read_bytes())
    text = client.get(f"/docs/{doc}/source").json()["text"].replace("<h2>잘한 점</h2>", "<h2>잘한 점")
    r = client.post(f"/docs/{doc}/source", json={"base": 0, "text": text}, headers=ORIGIN)
    assert r.status_code == 409 and "짝" in r.json()["warn"]
    assert client.get(f"/docs/{doc}/state").json()["v"] == 0
    r = client.post(f"/docs/{doc}/source", json={"base": 0, "text": text, "force": True}, headers=ORIGIN)
    assert r.json()["changed"] is True


def test_html_tab_gives_the_picked_elements_lines(client):
    src = (FIX / "slides.html").read_text(encoding="utf-8")
    doc = _upload(client, "slides.html", src.encode())
    k, e = next(
        (k, e)
        for k, e in enumerate(htmldoc.elements(src))
        if e.tag == "section" and 'id="s3"' in src[e.start : e.end]
    )
    assert client.get(f"/docs/{doc}/source", params={"k": k, "key": e.key}).json()["lines"] == [36, 44]


def test_typing_saves_by_element_number_and_enter_splits_with_new_numbers(client):
    doc = _upload(client, "slides.html", (FIX / "slides.html").read_bytes())
    src = (FIX / "slides.html").read_text(encoding="utf-8")
    elems = htmldoc.elements(src)
    k = next(i for i, e in enumerate(elems) if e.tag == "h2" and "잘한 점" in src[e.start : e.end])
    r = client.post(
        f"/docs/{doc}/split",
        json={"k": k, "key": elems[k].key, "head": "잘한 점", "tail": "", "as_p": True},
        headers=ORIGIN,
    ).json()
    assert (
        r["prev"] == 0
        and r["v"] == 1
        and r["tail"]["k"] == r["tail"]["shift_from"] == k + 1
        and r["tail"]["shift"] == 1
    )
    t = r["tail"]
    r2 = client.post(
        f"/docs/{doc}/block",
        json={"k": t["k"], "key": t["key"], "new": "새 문단", "align": "center"},
        headers=ORIGIN,
    ).json()
    assert r2["changed"] and r2["prev"] == 1 and r2["block"]["src"] == "새 문단"
    now = client.get(f"/docs/{doc}/download").content.decode()
    assert now == src.replace(
        "<h2>잘한 점</h2>", '<h2>잘한 점</h2>\n  <p style="text-align: center">새 문단</p>', 1
    )
    hist = [e for e in client.get(f"/docs/{doc}/events?once=1").json()["events"] if e["type"] == "edit"]
    assert "문단 나눔" in hist[0]["what"] and "정렬 가운데" in hist[1]["what"]
    # unchanged → no version; a refused split (a cell, or a stale number) says why
    same = client.post(
        f"/docs/{doc}/block", json={"k": t["k"], "key": r2["block"]["key"], "new": "새 문단"}, headers=ORIGIN
    ).json()
    assert same["changed"] is False and same["v"] == 2
    bad = client.post(
        f"/docs/{doc}/split", json={"k": 0, "key": "0" * 12, "head": "", "tail": ""}, headers=ORIGIN
    )
    assert bad.status_code == 409


def test_the_request_tells_claude_of_every_kind_of_hand_edit(client):
    doc = _upload(client, "slides.html", (FIX / "slides.html").read_bytes())
    store = client.app.state.store

    def el(tag, has):
        src = store.current(doc)
        return next(
            (k, e)
            for k, e in enumerate(htmldoc.elements(src))
            if e.tag == tag and has in src[e.start : e.end]
        )

    k, e = el("h2", "잘한 점")
    t = client.post(
        f"/docs/{doc}/split",
        json={"k": k, "key": e.key, "head": "잘한 점", "tail": "", "as_p": True},
        headers=ORIGIN,
    ).json()["tail"]
    client.post(
        f"/docs/{doc}/block", json={"k": t["k"], "key": t["key"], "new": "새로 쓴 문단"}, headers=ORIGIN
    )
    k, e = el("h2", "아쉬운 점")
    assert (
        client.post(
            f"/docs/{doc}/props",
            json={"k": k, "key": e.key, "style": {"text-align": "center"}},
            headers=ORIGIN,
        ).status_code
        == 200
    )
    k, e = el("h2", "2027 상반기")
    assert (
        client.post(
            f"/docs/{doc}/insert",
            json={"k": k, "key": e.key, "what": "table", "rows": 1, "cols": 2},
            headers=ORIGIN,
        ).status_code
        == 200
    )
    k, e = el("td", "")
    assert (
        client.post(
            f"/docs/{doc}/table", json={"k": k, "key": e.key, "op": "col_right"}, headers=ORIGIN
        ).status_code
        == 200
    )
    v = client.get(f"/docs/{doc}/source").json()
    client.post(
        f"/docs/{doc}/source",
        json={"base": v["v"], "text": v["text"].replace("웹 버전 리뉴얼", "웹 버전 전면 리뉴얼")},
        headers=ORIGIN,
    )
    text, _ = client.app.state.agent.request_text(doc, "표에 제목 행 넣어줘", None)
    hand = next(line for line in text.splitlines() if "그 사이 사람이 직접 고친 곳" in line)
    for said in ("문단 나눔", "새로 쓴 문단", "정렬 center", "표 넣음", "오른쪽에 열 넣음", "HTML 소스에서"):
        assert said in hand, said


# ── text that is no block of its own, and the other pages of a zip ──
def _post(client, path: str, body: dict, status: int = 200) -> dict:
    r = client.post(path, json=body, headers=ORIGIN)
    assert r.status_code == status, r.text
    return r.json()


def test_loose_and_script_made_text_are_saved_and_undone(client):
    page = '<html><body><li>항목<ul><li>안쪽</li></ul></li><div id="d"></div><script>d.textContent="만든 글"</script></body></html>'
    doc = _upload(client, "a.html", page.encode())
    shown = client.get(client.get(f"/docs/{doc}/state").json()["frame"]).text
    assert '"runs": [{"h": 0, "src": "항목"}]' in shown
    d = _post(client, f"/docs/{doc}/run", {"n": 0, "old": "항목", "new": "새 <b>항목</b>"})
    assert (d["v"], d["prev"], d["src"], d["block"]["k"]) == (1, 0, "새 <b>항목</b>", 0)
    assert _post(client, f"/docs/{doc}/made/find", {"text": "만든 글"}) == {"found": True}
    assert _post(client, f"/docs/{doc}/made", {"text": "만든 글", "new": "고친 글"})["v"] == 2
    text = client.get(f"/docs/{doc}/source").json()["text"]
    assert "<li>새 <b>항목</b><ul>" in text and 'textContent="고친 글"' in text
    assert "Claude" in _post(client, f"/docs/{doc}/made/find", {"text": "없는 글"}, 400)["error"]
    _post(client, f"/docs/{doc}/run", {"n": 0, "old": "옛 글", "new": "x"}, 409)
    _post(client, f"/docs/{doc}/undo", {})
    assert 'textContent="만든 글"' in client.get(f"/docs/{doc}/source").json()["text"]


def test_claude_is_told_which_script_made_text_was_clicked(client):
    doc = _upload(client)
    sent, shown = client.app.state.agent.request_text(doc, "이거 줄여 줘", {"made": "3 / 12 장"})
    assert "3 / 12 장" in sent and "스크립트" in sent and shown == "'3 / 12 장'"


def test_a_page_that_goes_elsewhere_stays_in_the_preview(client):
    page = '<html><head><meta http-equiv="refresh" content="0;url=https://example.com/"></head><body><p>글</p></body></html>'
    doc = _upload(client, "a.html", page.encode())
    shown = client.get(client.get(f"/docs/{doc}/state").json()["frame"]).text
    assert 'data-hpe-http-equiv="refresh"' in shown
    assert client.get(f"/docs/{doc}/download").content == page.encode()


def _pages_zip() -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("index.html", '<html><body><h1>목차</h1><iframe src="slides/2.html"></iframe></body></html>')
        for n in (10, 2):
            z.writestr(f"slides/{n}.html", f"<html><body><h1>{n}번 장</h1></body></html>".encode("cp949"))
        z.writestr("slides/a.png", PNG)
    return out.getvalue()


def test_every_html_file_of_a_zip_can_be_edited(client):
    doc = _upload(client, "덱.zip", _pages_zip(), "application/zip")
    state = client.get(f"/docs/{doc}/state").json()
    assert state["pages"] == ["index.html", "slides/2.html", "slides/10.html"] and state["main"] == "index.html"

    def retitle(old: str, new: str) -> None:
        got = client.get(f"/docs/{doc}/source").json()
        text = got["text"].replace(old, new)
        assert _post(client, f"/docs/{doc}/source", {"base": got["v"], "text": text})["changed"]

    retitle("목차", "차례")
    assert _post(client, f"/docs/{doc}/page", {"path": "slides/2.html"})["main"] == "slides/2.html"
    state = client.get(f"/docs/{doc}/state").json()
    assert state["encoding"] == "CP949" and state["can"] == {"undo": False, "redo": False}
    retitle("2번 장", "둘째 장")
    sent, _ = client.app.state.agent.request_text(doc, "제목은?", None)
    assert "slides/2.html" in sent and "둘째 장" in sent
    _post(client, f"/docs/{doc}/page", {"path": "index.html"})
    inner = client.get(f"/docs/{doc}/view/slides/2.html")  # in the index's frame: as it has been edited
    assert "둘째 장" in inner.content.decode("cp949")
    assert "sandbox" in inner.headers["content-security-policy"]
    assert "frame-ancestors" not in inner.headers["content-security-policy"]
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/docs/{doc}/download").content))
    assert sorted(z.namelist()) == ["index.html", "slides/10.html", "slides/2.html", "slides/a.png"]
    assert "차례" in z.read("index.html").decode() and "둘째 장" in z.read("slides/2.html").decode("cp949")
    _post(client, f"/docs/{doc}/undo", {})  # each page has its own undo
    assert "목차" in client.get(f"/docs/{doc}/source").json()["text"]
    _post(client, f"/docs/{doc}/page", {"path": "slides/2.html"})
    assert "둘째 장" in client.get(f"/docs/{doc}/source").json()["text"]
    _post(client, f"/docs/{doc}/page", {"path": "slides/a.png"}, 404)
    _post(client, f"/docs/{doc}/page", {"path": "../meta.json"}, 404)


def test_the_editor_has_a_way_back_to_the_list(client):
    page = client.get(f"/docs/{_upload(client)}").text
    assert re.search(r'<a class="button small home-link" href="/"[^>]*>.*?뒤로가기</a>', page)
    assert "data-page" not in page  # (one file: nothing to choose)
