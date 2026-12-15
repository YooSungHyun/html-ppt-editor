import io
import json
import re
import zipfile

import pytest
from bundles import make_bundle
from fastapi.testclient import TestClient

from html_ppt_editor import bundle, files
from html_ppt_editor.web import create_app

BASE = "http://127.0.0.1:8000"
ORIGIN = {"Origin": BASE}
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 64
SVG = b'<svg xmlns="http://www.w3.org/2000/svg" width="9" height="9"><circle r="4"/></svg>'
PIC, MARK, FONT, CODE = (f"{n:08x}-2222-4333-8444-555555555555" for n in (1, 2, 3, 4))
FILES = {
    PIC: ("image/png", PNG, False),
    MARK: ("image/svg+xml", SVG, True),
    FONT: ("font/woff2", b"wOF2 made up", False),
    CODE: ("text/javascript", b"window.ran = 1;", True),
}
PAGE = f"""<!DOCTYPE html>
<html lang="ko"><head>
<meta charset="utf-8"><title>가을 발표</title>
<style>@font-face {{ font-family: 'Deck'; src: url("{FONT}") format('woff2'); }}</style>
<script src="{CODE}" crossorigin="anonymous" integrity="sha384-x"></script>
</head><body>
<section class="s"><h1>가을 소식</h1><p>12만 명이 <b>다녀갔습니다</b></p><img src="{PIC}"></section>
<section class="s"><h2>둘째 장</h2><div style="background: url(&quot;{MARK}&quot;)">무늬</div></section>
<script>document.body.dataset.deck = 'on';</script>
</body></html>
"""
SHELL = make_bundle(PAGE, FILES, resources=[("logo", MARK)])


def page_of(shell: str) -> str:
    """The page, read the way a browser's JSON.parse gets it."""
    body = re.search(r'<script type="__bundler/template">([\s\S]*?)</script', shell)[1]
    return json.loads(body)


def test_the_page_and_its_files_are_taken_out():
    got = bundle.unpack(SHELL)
    assert got.page == PAGE
    assert got.parts == {uuid: (mime, data) for uuid, (mime, data, _) in FILES.items()}
    assert got.resources == {"logo": MARK}


@pytest.mark.parametrize("close", ["<\\/", "<\\u002F", "<\\u002f", "\\u003C/", "\\u003c/"])
def test_the_page_goes_back_and_only_the_edit_differs(close):
    shell = make_bundle(PAGE, FILES, close=close)
    assert bundle.fold(shell, PAGE) == shell
    edited = bundle.fold(shell, PAGE.replace("둘째 장", "마지막 장 </b>"))
    assert page_of(edited) == PAGE.replace("둘째 장", "마지막 장 </b>")
    assert edited == shell.replace("둘째 장", f"마지막 장 {close}b>")


def test_a_shell_escaped_in_ascii_stays_so():
    body = json.dumps(PAGE).replace("</", "<\\/")
    shell = SHELL.replace(json.dumps(PAGE, ensure_ascii=False).replace("</", "<\\/"), body)
    assert body in shell
    assert bundle.fold(shell, PAGE.replace("둘째", "셋째")) == shell.replace(
        "\\ub458\\uc9f8", "\\uc14b\\uc9f8"
    )


def test_a_commented_script_in_the_page_does_not_swallow_the_shell():
    new = PAGE.replace("<h1>", "<!-- <script>old()</script> --><h1>")
    folded = bundle.fold(SHELL, new)
    assert "<!-- <script" not in folded and page_of(folded) == new


@pytest.mark.parametrize(
    "shell",
    [
        "<html><body><p>그냥 글 __bundler/template</p></body></html>",
        make_bundle(PAGE, FILES, frames=[PIC]),  # pages in frames
        make_bundle(PAGE.replace("<script src", '<script type="module" src'), FILES),
        make_bundle(PAGE.replace("<script src", '<script type="text/babel" src'), FILES),
        make_bundle(PAGE, {"../../evil": ("text/html", b"x", False)}),
        SHELL.replace('"<!DOCTYPE', '<!DOCTYPE'),  # the string is broken
        SHELL.replace("가을 소식", "\\ud83d"),  # half a character
    ],
)  # fmt: skip
def test_what_cannot_be_taken_out_is_left_as_it_is(shell):
    assert bundle.unpack(shell) is None
    up = files.read_upload("a.html", shell.encode())
    assert up.bundle is None and up.text == shell


def test_a_file_that_cannot_be_read_is_empty_and_an_odd_type_is_not_passed_on():
    broken = SHELL.replace('"compressed": true', '"compressed": true, "x": 1').replace(
        "image/png", "image/png\\r\\nX: y"
    )
    broken = re.sub(r'(svg\+xml", "compressed": true, "x": 1, "data": ")[^"]+', r"\1AAAA", broken)
    got = bundle.unpack(broken)
    assert got.parts[MARK] == ("image/svg+xml", b"")
    assert got.parts[PIC] == ("application/octet-stream", PNG)


def test_a_bundle_that_is_too_big_unpacked_is_refused(monkeypatch):
    big = make_bundle(PAGE, {PIC: ("image/svg+xml", b"0" * 5_000_000, True)})
    monkeypatch.setattr(bundle, "UNPACKED_MAX", 1_000_000)
    with pytest.raises(files.UploadError, match="풀면 너무 큽니다"):
        files.read_upload("a.html", big.encode())


# ── through the web app ──
@pytest.fixture
def client(tmp_path):
    with TestClient(create_app(tmp_path, node=None), base_url=BASE) as c:
        yield c


def _upload(client, name: str, data: bytes) -> str:
    r = client.post("/docs", files={"file": (name, data)}, headers={**ORIGIN, "Accept": "application/json"})
    assert r.status_code == 200, r.text
    return r.json()["id"]


def _retitle(client, doc: str) -> None:
    got = client.get(f"/docs/{doc}/source").json()
    r = client.post(
        f"/docs/{doc}/source",
        json={"base": got["v"], "text": got["text"].replace("가을 소식", "겨울 소식")},
        headers=ORIGIN,
    )
    assert r.json()["changed"], r.text


def test_a_packed_page_is_edited_and_downloaded_in_its_shell(client):
    data = SHELL.encode()
    doc = _upload(client, "발표.html", data)
    state = client.get(f"/docs/{doc}/state").json()
    assert (state["kind"], state["missing"], state["sealed"]) == ("html", [], False)
    assert client.get(f"/docs/{doc}/download").content == data
    _retitle(client, doc)
    out = client.get(f"/docs/{doc}/download")
    assert out.headers["content-type"].startswith("text/html")
    assert out.content == data.replace("가을 소식".encode(), "겨울 소식".encode())


def test_the_preview_draws_what_the_loader_would(client):
    doc = _upload(client, "발표.html", SHELL.encode())
    shown = client.get(client.get(f"/docs/{doc}/state").json()["frame"]).text
    assert "data-hpe-e" in shown and "__bundler" not in shown
    assert 'url("data:font/woff2;base64,d09GMiBtYWRlIHVw")' in shown  # a font is written in
    assert f'<script src="{CODE}"></script>' in shown  # a script comes by its address, without CORS
    assert f'window.__resources={{"logo": "{MARK}"}}' in shown
    for uuid, (mime, content, _) in FILES.items():
        got = client.get(f"/docs/{doc}/view/{uuid}")
        assert got.content == content and got.headers["content-type"].startswith(mime)
        assert "sandbox" in got.headers["content-security-policy"]
    assert client.get(f"/docs/{doc}/view/{PIC[:-1]}0").status_code == 404
    assert client.get(f"/docs/{doc}/view/x/{PIC}").status_code == 404


def test_a_packed_page_in_a_zip(client):
    page = SHELL.replace("<h2>", '<video src=\\"video/a.mp4\\"><\\/video><h2>')
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        z.writestr("deck/발표.html", page)
        z.writestr("deck/video/a.mp4", b"film")
    doc = _upload(client, "발표.zip", out.getvalue())
    state = client.get(f"/docs/{doc}/state").json()
    assert (state["kind"], state["missing"]) == ("zip", [])
    assert client.get(f"/docs/{doc}/view/deck/{PIC}").content == PNG
    assert client.get(f"/docs/{doc}/view/deck/video/a.mp4").content == b"film"
    _retitle(client, doc)
    z = zipfile.ZipFile(io.BytesIO(client.get(f"/docs/{doc}/download").content))
    assert sorted(z.namelist()) == ["deck/video/a.mp4", "deck/발표.html"]
    assert z.read("deck/발표.html").decode() == page.replace("가을 소식", "겨울 소식")


def test_a_packed_page_that_cannot_be_taken_out_says_so(client):
    doc = _upload(client, "앱.html", make_bundle(PAGE, FILES, frames=[PIC]).encode())
    assert client.get(f"/docs/{doc}/state").json()["sealed"] is True


def test_claude_is_told_what_the_uuids_are(client):
    doc = _upload(client, "발표.html", SHELL.encode())
    sent, _ = client.app.state.agent.request_text(doc, "제목을 줄여 줘", None)
    assert "uuid" in sent and "가을 소식" in sent and "Unpacking" not in sent
