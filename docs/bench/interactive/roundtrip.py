"""Round-trip check of "Interactive HTML Editor & Renderer" (https://html.mncoleman.com/).

Loads the made-up fixture tests/fixtures/cardnews.html (and a few byte variants)
through the site's Import button in headless Chromium, does one edit per case the
way a user would, exports, and compares the exported bytes with the input.

Every non-GET request from the page is aborted and every request is logged, so the
log shows the file never leaves the browser (the site is a static page).

Run from the project folder:
    uv run python docs/bench/interactive/roundtrip.py
Writes out/ (inputs, exports, diffs, screenshots) and out/result.json next to this file.
"""

from __future__ import annotations

import difflib
import hashlib
import json
import sys
from pathlib import Path
from urllib.parse import urlparse

from playwright.sync_api import sync_playwright

URL = "https://html.mncoleman.com/"
HERE = Path(__file__).resolve().parent
OUT = HERE / "out"
FIXTURE = HERE.parents[2] / "tests" / "fixtures" / "cardnews.html"


def make_inputs() -> dict[str, Path]:
    OUT.mkdir(exist_ok=True)
    src = FIXTURE.read_bytes()
    variants = {
        "cardnews.html": src,
        "cardnews-crlf.html": src.replace(b"\n", b"\r\n"),
        "cardnews-bom.html": b"\xef\xbb\xbf" + src,
        "euckr.html": (
            '<!doctype html><html lang="ko"><head><meta charset="euc-kr">'
            "<title>테스트</title></head><body><h1>가을 소식</h1><p>안녕하세요</p></body></html>\n"
        ).encode("cp949"),
    }
    paths = {}
    for name, data in variants.items():
        p = OUT / f"in-{name}"
        p.write_bytes(data)
        paths[name] = p
    return paths


def changed_span(a: bytes, b: bytes) -> dict:
    """Byte offsets in the input that differ, as one span: common prefix and suffix."""
    n = min(len(a), len(b))
    p = 0
    while p < n and a[p] == b[p]:
        p += 1
    s = 0
    while s < n - p and a[len(a) - 1 - s] == b[len(b) - 1 - s]:
        s += 1
    return {"in_from": p, "in_to": len(a) - s, "out_from": p, "out_to": len(b) - s,
            "in_removed": a[p:len(a) - s][:300].decode("utf-8", "replace"),
            "out_added": b[p:len(b) - s][:300].decode("utf-8", "replace")}


def write_diff(a: bytes, b: bytes, name: str) -> int:
    def lines(x: bytes) -> list[str]:
        t = x.decode("utf-8", "replace").replace("\r", "\\r")
        return [ln if len(ln) <= 200 else ln[:200] + f"…(+{len(ln) - 200} chars)" for ln in t.split("\n")]
    d = list(difflib.unified_diff(lines(a), lines(b), "input", "export", lineterm="", n=1))
    (OUT / f"diff-{name}.txt").write_text("\n".join(d) + "\n", encoding="utf-8")
    return sum(1 for ln in d if ln.startswith("@@"))


class Run:
    def __init__(self, pw):
        self.browser = pw.chromium.launch()
        self.requests: list[dict] = []

    def new_page(self, case: str):
        ctx = self.browser.new_context(accept_downloads=True, viewport={"width": 1440, "height": 900})

        def route(r):
            rec = {"case": case, "method": r.request.method, "host": urlparse(r.request.url).netloc,
                   "url": r.request.url[:160]}
            self.requests.append(rec)
            if r.request.method != "GET":
                rec["aborted"] = True
                r.abort()
            else:
                r.continue_()

        ctx.route("**/*", route)
        page = ctx.new_page()
        page.on("console", lambda m: m.type == "error" and print(f"[{case}] console error: {m.text[:200]}"))
        page.goto(URL, wait_until="networkidle")
        return ctx, page

    @staticmethod
    def import_file(page, path: Path):
        page.set_input_files("#file-input", str(path))
        page.wait_for_selector("#editor:not([hidden])")
        page.frame_locator("#canvas").locator("body").wait_for()
        page.wait_for_timeout(500)

    @staticmethod
    def export(page, name: str) -> bytes:
        with page.expect_download() as dl:
            page.click("#tb-export")
        p = OUT / f"out-{name}"
        dl.value.save_as(p)
        return p.read_bytes()


def blur_by_clicking_elsewhere(cv):
    cv.locator("section.card").nth(4).locator("p").click()  # selects another element, as a user would
    cv.locator("section.card").nth(4).page.wait_for_timeout(400)


def main() -> int:
    inputs = make_inputs()
    results = []
    with sync_playwright() as pw:
        run = Run(pw)

        def case(name: str, inp: str, action=None, note: str = ""):
            ctx, page = run.new_page(name)
            if name == "noedit":
                page.screenshot(path=str(OUT / "shot-0-empty.png"))
            run.import_file(page, inputs[inp])
            cv = page.frame_locator("#canvas")
            extra = {}
            if action:
                extra = action(page, cv) or {}
            data = run.export(page, f"{name}.html")
            src = inputs[inp].read_bytes()
            rec = {"case": name, "input": inp, "in_bytes": len(src), "out_bytes": len(data),
                   "identical": src == data, "in_sha256": hashlib.sha256(src).hexdigest()[:16],
                   "out_sha256": hashlib.sha256(data).hexdigest()[:16], "note": note, **extra}
            if src != data:
                rec["span"] = changed_span(src, data)
                rec["diff_hunks"] = write_diff(src, data, name)
                rec["crlf_in"] = src.count(b"\r\n")
                rec["crlf_out"] = data.count(b"\r\n")
            results.append(rec)
            print(json.dumps({k: v for k, v in rec.items() if k != "span"}, ensure_ascii=False))
            ctx.close()

        # 0. scripts in the canvas: does the fixture's script run? (it would draw 3 bars into #trend)
        def inspect(page, cv):
            page.wait_for_timeout(800)
            bars = cv.locator("#trend i").count()
            li = cv.locator("section.card").nth(1).locator("li").first.inner_html()
            sandbox = page.get_attribute("#canvas", "sandbox")
            cv.locator("section.card").nth(1).locator("h2").click()
            page.wait_for_timeout(400)
            page.screenshot(path=str(OUT / "shot-1-loaded-selected.png"))
            crumbs = page.inner_text("#status-breadcrumbs")
            return {"script_bars_drawn": bars, "first_li_html": li, "iframe_sandbox": sandbox,
                    "breadcrumbs": crumbs}
        case("noedit", "cardnews.html", inspect, "import then export, nothing touched")
        case("noedit-crlf", "cardnews-crlf.html", note="CRLF variant, nothing touched")
        case("noedit-bom", "cardnews-bom.html", note="UTF-8 BOM variant, nothing touched")
        case("noedit-euckr", "euckr.html", note="EUC-KR file with meta charset, nothing touched")

        # 1. inline text edit of the 2nd card's title
        def text_edit(page, cv):
            h2 = cv.locator("section.card").nth(1).locator("h2")
            h2.dblclick()
            page.keyboard.press("Control+A")
            page.keyboard.type("방문객 12만 명")
            page.screenshot(path=str(OUT / "shot-2-inline-edit.png"))
            blur_by_clicking_elsewhere(cv)
            return {"h2_after": h2.inner_html()}
        case("text-edit", "cardnews.html", text_edit, "double-click h2 of card 2, select all, type, click elsewhere")
        case("text-edit-crlf", "cardnews-crlf.html", text_edit, "same edit on the CRLF variant")

        # 2. bold via the browser's own contenteditable shortcut (the editor has no format toolbar)
        def bold(page, cv):
            p = cv.locator("section.card").nth(0).locator("p.date")
            p.dblclick()
            page.keyboard.press("Control+A")
            page.keyboard.press("Control+B")
            blur_by_clicking_elsewhere(cv)
            return {"date_after": p.inner_html()}
        case("bold-ctrl-b", "cardnews.html", bold, "double-click p.date, select all, Ctrl+B, click elsewhere")

        # 3. undo after a text edit
        def edit_then_undo(page, cv):
            text_edit(page, cv)
            page.click("#tb-undo")
            page.wait_for_timeout(600)
            return {}
        case("text-edit-undo", "cardnews.html", edit_then_undo, "text edit, then the Undo button")

        # 4. delete an element with the toolbar
        def delete(page, cv):
            cv.locator("p.ref").click()
            page.click("#tb-delete")
            page.wait_for_timeout(400)
            return {}
        case("delete", "cardnews.html", delete, "click p.ref, toolbar Delete")

        # 5. move a whole card up: pick a child, Select parent, Move up
        def move_up(page, cv):
            cv.locator("section.card").nth(2).locator(".kicker").click()
            page.click("#tb-parent")
            page.click("#tb-move-up")
            page.wait_for_timeout(400)
            return {"breadcrumbs": page.inner_text("#status-breadcrumbs")}
        case("move-up", "cardnews.html", move_up, "card 3 selected via Select parent, Move up")

        # 6. style panel: font size of the cover title
        def style(page, cv):
            cv.locator("h1").click()
            page.wait_for_timeout(300)
            inp = page.locator('#props-style .prop-row:has(label:text-is("Size")) input').first
            inp.fill("40px")
            inp.press("Tab")
            page.wait_for_timeout(600)
            return {}
        case("style-size", "cardnews.html", style, "click h1, Style panel Size = 40px")

        # 7. Source mode without edits: export while in Source, and after going back to Visual
        def to_source(page, cv):
            page.click('.mode-btn[data-mode="source"]')
            page.wait_for_selector(".cm-editor", timeout=20000)
            page.wait_for_timeout(500)
            page.screenshot(path=str(OUT / "shot-3-source.png"))
            return {}
        case("source-toggle", "cardnews.html", to_source, "switch to Source, export without editing")

        def source_and_back(page, cv):
            to_source(page, cv)
            page.click('.mode-btn[data-mode="visual"]')
            page.frame_locator("#canvas").locator("h2").first.wait_for()
            page.wait_for_timeout(500)
            return {}
        case("source-roundtrip", "cardnews.html", source_and_back, "Visual -> Source -> Visual, export without editing")

        run.browser.close()

    hosts = sorted({(r["method"], r["host"]) for r in run.requests})
    aborted = [r for r in run.requests if r.get("aborted")]
    summary = {"url": URL, "fixture": str(FIXTURE), "cases": results,
               "request_hosts": hosts, "aborted_non_get": aborted, "requests_total": len(run.requests)}
    (OUT / "result.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    print("hosts:", hosts)
    print("aborted non-GET:", len(aborted))
    return 0


if __name__ == "__main__":
    sys.exit(main())
