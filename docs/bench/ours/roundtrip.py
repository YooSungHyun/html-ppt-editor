"""The same round-trip cases as the 'Interactive HTML Editor' benchmark, run on this service's real HTTP API
(FastAPI TestClient, in-process; no Claude). For each: identical bytes when nothing is edited, and when something is
edited, whether everything outside the edited element is byte-identical."""
import codecs, json, sys, tempfile
from pathlib import Path
from fastapi.testclient import TestClient
from html_ppt_editor import htmldoc
from html_ppt_editor.web import create_app

ROOT = Path(__file__).resolve().parents[3]
CARD = (ROOT / "tests/fixtures/cardnews.html").read_bytes()
EUCKR = ('<!doctype html>\n<html lang="ko"><head><meta charset="euc-kr"><title>한글 페이지</title></head>\n'
         '<body><h1>안녕하세요</h1><p>똠방각하 뷁 - 완성형에 없는 글자</p></body></html>\n').encode("cp949")
B = "http://127.0.0.1:8000"; O = {"Origin": B}

def upload(c, name, data):
    return c.post("/docs", files={"file": (name, data, "text/html")}, headers={**O, "Accept": "application/json"}).json()["id"]

def down(c, doc):
    return c.get(f"/docs/{doc}/download").content

def outside_same(before: bytes, after: bytes, old: bytes, new: bytes) -> bool:
    return before.count(old) == 1 and after == before.replace(old, new)

def frag(src, text):
    return next(i for i, f in enumerate(htmldoc.fragments(src)) if src[f.inner:f.inner_end] == text)

def elem(src, tag, needle):
    return next((k, e) for k, e in enumerate(htmldoc.elements(src)) if e.tag == tag and needle in src[e.start:e.end])

cases = []
with tempfile.TemporaryDirectory() as data, TestClient(create_app(Path(data), node=None), base_url=B) as c:
    for name, raw in (("noedit", CARD), ("noedit-crlf", CARD.replace(b"\n", b"\r\n")), ("noedit-bom", codecs.BOM_UTF8 + CARD), ("noedit-euckr", EUCKR)):
        doc = upload(c, "x.html", raw)
        cases.append({"case": name, "identical": down(c, doc) == raw})
    for name, raw in (("text-edit", CARD), ("text-edit-crlf", CARD.replace(b"\n", b"\r\n"))):
        doc = upload(c, "x.html", raw); src = raw.decode()
        n = frag(src, "석 달 연속<br>늘었습니다")
        c.post(f"/docs/{doc}/patch", json={"n": n, "old": "석 달 연속<br>늘었습니다", "new": "석 달 내리 늘었습니다"}, headers=O)
        cases.append({"case": name, "outside_identical": outside_same(raw, down(c, doc), "석 달 연속<br>늘었습니다".encode(), "석 달 내리 늘었습니다".encode())})
    doc = upload(c, "x.html", CARD); src = CARD.decode()
    n = frag(src, "2026.10.01 · 12호")
    c.post(f"/docs/{doc}/patch", json={"n": n, "old": "2026.10.01 · 12호", "new": "<b>2026.10.01 · 12호</b>"}, headers=O)
    cases.append({"case": "bold", "outside_identical": outside_same(CARD, down(c, doc), "2026.10.01 · 12호".encode(), "<b>2026.10.01 · 12호</b>".encode())})
    c.post(f"/docs/{doc}/undo", headers=O)
    cases.append({"case": "bold-undo", "identical": down(c, doc) == CARD})
    doc = upload(c, "x.html", CARD)
    k, e = elem(src, "p", 'class="ref"')
    c.post(f"/docs/{doc}/element", json={"k": k, "key": e.key, "op": "del"}, headers=O)
    line = b'    <p class="ref">\xec\x9e\x90\xeb\xa3\x8c: \xec\xa7\x80\xec\x96\xb4\xeb\x82\xb8 \xed\x86\xb5\xea\xb3\x84</p>\n'
    cases.append({"case": "delete", "outside_identical": outside_same(CARD, down(c, doc), line, b"")})
    doc = upload(c, "x.html", CARD)
    k, e = elem(src, "section", "석 달 연속")
    c.post(f"/docs/{doc}/element", json={"k": k, "key": e.key, "op": "up"}, headers=O)
    out = down(c, doc).decode()
    secs = [s for s in src.split("<section")]
    cases.append({"case": "move-up", "same_bytes_reordered": sorted(out) == sorted(src) and out.index("석 달 연속") < out.index("지난달 방문객은")})
    # a property set through the properties panel (S17), then taken off again: only the start tag, and no residue
    doc = upload(c, "x.html", CARD)
    k, e = elem(src, "p", 'class="date"')
    c.post(f"/docs/{doc}/props", json={"k": k, "key": e.key, "style": {"text-align": "center", "line-height": "1.6"}}, headers=O)
    set_ok = outside_same(CARD, down(c, doc), b'<p class="date">', b'<p class="date" style="text-align: center; line-height: 1.6">')
    now = down(c, doc).decode(); k, e = elem(now, "p", 'class="date"')
    c.post(f"/docs/{doc}/props", json={"k": k, "key": e.key, "style": {"text-align": None, "line-height": None}}, headers=O)
    cases.append({"case": "style-size", "outside_identical": set_ok, "taken_off_identical": down(c, doc) == CARD})
    # the HTML tab (S15) opened and applied without a change: no version, the same bytes (UTF-8, CRLF, BOM, EUC-KR)
    for name, raw in (("source-toggle", CARD), ("source-toggle-crlf", CARD.replace(b"\n", b"\r\n")), ("source-toggle-bom", codecs.BOM_UTF8 + CARD), ("source-toggle-euckr", EUCKR)):
        doc = upload(c, "x.html", raw)
        view = c.get(f"/docs/{doc}/source").json()
        r = c.post(f"/docs/{doc}/source", json={"base": view["v"], "text": view["text"]}, headers=O).json()
        cases.append({"case": name, "identical": down(c, doc) == raw and r.get("changed") is False})
    # Enter then Backspace (S16): split, then joined again — the same bytes
    doc = upload(c, "x.html", CARD.replace(b"\n", b"\r\n"))
    crlf = CARD.replace(b"\n", b"\r\n").decode(); k, e = elem(crlf, "p", "다음 호는")
    t = c.post(f"/docs/{doc}/split", json={"k": k, "key": e.key, "head": "다음 호는 ", "tail": "11월 1일에 나옵니다."}, headers=O).json()["tail"]
    split_crlf = b"\n" not in down(c, doc).replace(b"\r\n", b"")
    c.post(f"/docs/{doc}/join", json={"k": t["k"], "key": t["key"], "merged": "다음 호는 11월 1일에 나옵니다."}, headers=O)
    cases.append({"case": "split-join-crlf", "split_stays_crlf": split_crlf, "identical": down(c, doc) == CARD.replace(b"\n", b"\r\n")})
(Path(__file__).parent / "result.json").write_text(json.dumps(cases, ensure_ascii=False, indent=1))
for c_ in cases: print(c_)
