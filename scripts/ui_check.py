"""Use the editor in a real (headless) browser the way a person would, and check what they would see.

Starts its own server on a free port with an empty data folder, then:
  A  card deck: upload on the list page -> editor; the deck's script ran in the preview; the frame cannot reach the
     page; a forged message from the frame starts nothing; the missing picture is reported
  B  one real Claude request typed in the chat (unless --no-claude): the reply streams in, the version goes up and
     the preview shows the new title
  C  by hand: edit mode, double click a title, type, Enter -> new version; bold the whole title -> new version;
     undo -> the downloaded file is the version before the bold
  D  pick a list item, delete it with the button -> it is gone from the preview
  E  a horizontally scrolling deck that remembers its view mode in localStorage: after a redraw it is still on
     card 5 and in the same mode
  F  a zip with a picture: the picture shows, the download is a zip
Screenshots go to --out. Exit code 0 when every check holds.
usage: uv run python scripts/ui_check.py --out .harness/evidence/S10 [--no-claude]
"""

import argparse
import io
import json
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
CARD = ROOT / "tests" / "fixtures" / "cardnews.html"
SLIDES_FILE = ROOT / "tests" / "fixtures" / "slides.html"
PNG_RED = (
    b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x10\x00\x00\x00\x10\x08\x02\x00\x00\x00\x90\x91h6\x00\x00\x00"
    b"\x19IDATx\x9cc\xf8\xcf\xc0\x80\x17\x8c\x8aF\x05\xa3\x82QA\x02\x00\x0b^\x03\xfd\x8b\x82\x9e\x8a\x00\x00\x00\x00IEND\xaeB`\x82"
)
OVERFLOW = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>넘치는 카드</title>
<style>.card{width:360px;height:200px;overflow:hidden;border:1px solid #ccc;margin:12px;padding:16px;box-sizing:border-box;font:16px/1.5 sans-serif}</style></head>
<body>
<section class="card"><h2>첫째</h2><p>짧은 글</p></section>
<section class="card"><h2>둘째</h2><p>아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다.
아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다.
아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다. 아주 긴 글이 이어집니다.</p></section>
<section class="card"><h2>셋째</h2><p>짧은 글</p></section>
</body></html>
"""
DECO = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>장식 카드</title>
<style>.card{position:relative;width:360px;height:220px;overflow:hidden;border:1px solid #ccc;margin:12px;padding:16px;box-sizing:border-box;font:16px/1.5 sans-serif}
.circle{position:absolute;right:-60px;bottom:-60px;width:140px;height:140px;border-radius:50%;background:#fd9}
.ribbon{position:absolute;top:14px;right:-30px;transform:rotate(45deg);background:#e33;color:#fff;padding:2px 40px;font-size:12px}</style></head>
<body>
<section class="card"><h2>장식 원</h2><p>글은 카드 안에 들어갑니다.</p><div class="circle"></div></section>
<section class="card"><h2>띠</h2><p>글은 카드 안에 들어갑니다.</p><span class="ribbon">NEW</span></section>
</body></html>
"""
HIDDEN = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>한 장씩</title>
<style>.slide{display:none;width:560px;height:240px;overflow:hidden;padding:20px;box-sizing:border-box;border:1px solid #ccc;font:18px/1.6 sans-serif}
.slide.on{display:block}</style></head>
<body>
<section class="slide on"><h2>첫 장</h2><p>짧은 글</p></section>
<section class="slide"><h2>둘째 장</h2><p>짧은 글</p></section>
<section class="slide"><h2>셋째 장</h2><p>긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다.
긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다.
긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다. 긴 글이 이어집니다.</p></section>
<button id="next">다음</button>
<script>var i=0,s=document.querySelectorAll('.slide');document.getElementById('next').onclick=function(){s[i].classList.remove('on');i=(i+1)%s.length;s[i].classList.add('on');};</script>
</body></html>
"""
CLIPPED = (
    """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>안에서 잘린 글</title>
<style>.card{position:relative;width:340px;height:260px;overflow:hidden;padding:20px;box-sizing:border-box;border:1px solid #ccc;margin:10px;font:15px/1.5 sans-serif}
pre{height:120px;overflow:auto;margin:0;background:#eee}h2.ell{white-space:nowrap;overflow:hidden;text-overflow:ellipsis;margin:0 0 8px}
.wide{overflow-x:auto}.wide td{white-space:nowrap;border:1px solid #ccc;padding:2px 8px}
.cap{position:absolute;left:20px;right:20px;top:150px}</style></head>
<body>
<section class="card"><h2>코드</h2><pre>"""
    + "\n".join(f"line {i:02d}: print('hello world {i}')" for i in range(1, 40))
    + """</pre></section>
<section class="card"><h2 class="ell">아주 긴 제목이 한 줄로 말줄임표와 함께 잘리도록 일부러 만든 제목입니다 정말 깁니다</h2><p>본문은 짧습니다.</p></section>
<section class="card"><h2>넓은 표</h2><div class="wide"><table><tr><td>가나다라마바사아자차카타파하</td><td>가나다라마바사아자차카타파하</td><td>가나다라마바사아자차카타파하</td></tr></table></div></section>
<section class="card"><h2>놓인 설명</h2><p class="cap">이 설명은 절대 위치로 놓였는데 너무 길어서 카드 아래로 잘립니다. 이 설명은 절대 위치로 놓였는데 너무 길어서 카드 아래로 잘립니다. 이 설명은 절대 위치로 놓였는데 너무 길어서 카드 아래로 잘립니다.</p></section>
</body></html>
"""
)
ANIM = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>등장 애니메이션</title>
<style>.card{width:340px;height:240px;overflow:hidden;padding:20px;box-sizing:border-box;border:1px solid #ccc;margin:10px;font:16px/1.5 sans-serif}
.card li{opacity:0;animation:rise .6s ease-out forwards}.card li:nth-child(2){animation-delay:.4s}.card li:nth-child(3){animation-delay:.8s}
@keyframes rise{from{opacity:0;transform:translateY(80px)}to{opacity:1;transform:none}}</style></head>
<body>
<section class="card"><h2>차례로 나타남</h2><ul><li>첫째 항목</li><li>둘째 항목</li><li>셋째 항목</li></ul></section>
<section class="card"><h2>둘째 장</h2><p>짧은 글</p></section>
</body></html>
"""
SWIPE = """<!doctype html><html lang="ko"><head><meta charset="utf-8"><title>넘겨보기 덱</title>
<style>body{margin:0;font-family:sans-serif}.wrap{width:460px}
#deck{display:flex;gap:10px;overflow-x:auto;scroll-behavior:smooth;scroll-snap-type:x mandatory}
.card{flex:0 0 420px;height:260px;scroll-snap-align:start;background:#f3f3f3;border:1px solid #ccc;box-sizing:border-box;padding:20px}
body[data-mode=swipe] .card{background:#e6f2fb}#pos{font:14px sans-serif}</style></head>
<body><div class="wrap"><div id="deck">
<section class="card"><h2>첫째 장</h2></section>
<section class="card"><h2>둘째 장</h2></section>
<section class="card"><h2>셋째 장</h2></section>
<section class="card"><h2>넷째 장</h2></section>
<section class="card"><h2>다섯째 장</h2><p>여기를 고칩니다</p></section>
<section class="card"><h2>여섯째 장</h2></section>
</div><p id="pos"></p></div>
<script>
// like a real card kit: remembers the view in localStorage, keeps a "current card" from the scroll position, and
// re-fits its zoom on load and when fonts are ready (which resets the layout under a smooth scroll in progress)
var m=null;try{m=localStorage.getItem("mode")}catch(e){}document.body.setAttribute("data-mode",m||"grid");
var deck=document.getElementById("deck"),wrap=document.querySelector(".wrap"),cur=0;
function step(){return deck.querySelector(".card").offsetWidth+10}
function show(){document.getElementById("pos").textContent=(cur+1)+" / 6"}
deck.addEventListener("scroll",function(){cur=Math.round(deck.scrollLeft/step());show()},{passive:true});
function refit(){wrap.style.zoom="";void wrap.offsetWidth;wrap.style.zoom=String(Math.min(1,innerWidth/wrap.offsetWidth))}
show();refit();addEventListener("load",refit);if(document.fonts&&document.fonts.ready)document.fonts.ready.then(refit);setTimeout(refit,300);
</script>
</body></html>
"""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", default=str(ROOT / ".harness" / "evidence" / "ui"))
    parser.add_argument("--no-claude", action="store_true")
    parser.add_argument(
        "--real-deck",
        default="",
        help="a card deck built with the card kit: also check that it keeps card 5 over three redraws",
    )
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    checks: list[dict] = []

    def check(name: str, ok: bool, detail: str = "") -> None:
        checks.append({"check": name, "ok": bool(ok), "detail": detail[:300]})
        print(
            ("ok   " if ok else "FAIL ") + name + (f" — {detail[:200]}" if detail and not ok else ""),
            flush=True,
        )

    port = free_port()
    data = tempfile.mkdtemp(prefix="hpe-ui-")
    log = open(out / "server.log", "w")
    server = subprocess.Popen(
        [sys.executable, "-m", "html_ppt_editor", "--port", str(port), "--data", data], stdout=log, stderr=log
    )
    base = f"http://127.0.0.1:{port}"
    try:
        for _ in range(100):
            try:
                urllib.request.urlopen(base + "/", timeout=1)
                break
            except OSError:
                time.sleep(0.2)
        with sync_playwright() as pw:
            browser = pw.chromium.launch()
            context = browser.new_context(viewport={"width": 1440, "height": 900}, accept_downloads=True)
            page = context.new_page()
            page_errors: list[str] = []
            page.on("pageerror", lambda e: page_errors.append(str(e)))

            # ── A ─────────────────────────────────────────────────────
            page.goto(base + "/")
            page.screenshot(path=str(out / "A1-home.png"))
            page.set_input_files("input[type=file]", str(CARD))
            page.wait_for_url("**/docs/*")
            doc_url = page.url
            frame_el = page.locator("iframe[data-frame]")
            frame = frame_el.content_frame
            expect(frame.locator("section.card").first).to_be_visible()
            page.wait_for_timeout(1200)
            bars = frame.locator("#trend i").count()
            check("A: the deck's own script ran in the preview (3 chart bars)", bars == 3, f"bars={bars}")
            f = next(fr for fr in page.frames if "/view/" in fr.url)
            reach = f.evaluate(
                "() => { try { return String(!!parent.document.body) } catch (e) { return 'blocked:' + e.name } }"
            )
            check("A: the frame cannot reach the editor page", reach.startswith("blocked"), reach)
            cookie = f.evaluate(
                "() => { try { return document.cookie } catch (e) { return 'blocked:' + e.name } }"
            )
            check(
                "A: the frame has no cookies of the editor", cookie in ("", "blocked:SecurityError"), cookie
            )
            n_before = len(
                json.loads(
                    urllib.request.urlopen(doc_url.replace("/docs/", "/docs/") + "/events?once=1").read()
                )["events"]
            )
            f.evaluate(
                "() => { parent.postMessage({hpe: 1, kind: 'send', text: '모두 지워'}, '*'); parent.postMessage({hpe: 1, kind: 'patch', n: 'x'}, '*'); }"
            )
            page.wait_for_timeout(800)
            n_after = len(json.loads(urllib.request.urlopen(doc_url + "/events?once=1").read())["events"])
            check("A: forged frame messages start nothing", n_before == n_after, f"{n_before} -> {n_after}")
            missing = page.locator("[data-missing]")
            check(
                "A: the missing picture is reported",
                missing.is_visible() and "img/night.jpg" in missing.inner_text(),
                missing.inner_text(),
            )
            page.screenshot(path=str(out / "A2-editor.png"))

            # ── B ─────────────────────────────────────────────────────
            if not args.no_claude:
                page.evaluate(
                    """() => { window.__sawLive = false; new MutationObserver(() => {
                        if (document.querySelector('.ev.reply.live')) window.__sawLive = true; })
                        .observe(document.querySelector('[data-log]'), {subtree: true, childList: true, attributes: true, characterData: true}); }"""
                )
                page.fill("#ask-text", "3번째 장 제목의 '늘었습니다'를 '올랐습니다'로 바꿔줘.")
                page.keyboard.press("Enter")
                expect(page.locator("[data-stop]")).to_be_visible(timeout=5000)
                expect(page.locator("[data-ver]")).to_have_text("판 1", timeout=180000)
                expect(page.locator("[data-send]")).to_be_enabled(timeout=180000)
                frame = page.locator("iframe[data-frame]").content_frame
                expect(frame.locator("h2", has_text="올랐습니다")).to_be_visible(timeout=15000)
                reply = page.locator(".ev.reply").last.inner_text()
                check("B: Claude's reply is shown", len(reply) > 5, reply)
                check("B: the reply streamed in (a live reply was seen)", page.evaluate("window.__sawLive"))
                check("B: the preview shows the new title", True)
                check("B: after the reply the stop button is gone", page.locator("[data-stop]").is_hidden())
                check(
                    "B: the version line names the version",
                    page.locator(".ev.version").last.inner_text() == "판 1",
                    page.locator(".ev.version").last.inner_text(),
                )
                page.screenshot(path=str(out / "B1-after-claude.png"))
                v_hand = 2
            else:
                v_hand = 1

            # ── C ─────────────────────────────────────────────────────
            page.click('[data-tab="edit"]')
            frame = page.locator("iframe[data-frame]").content_frame
            title = frame.locator("h2", has_text="야간 개장을")
            title.dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("End")
            page.keyboard.press("Control+End")
            page.keyboard.type("!")
            page.screenshot(path=str(out / "C1-typing.png"))
            page.keyboard.press("Enter")
            expect(page.locator("[data-ver]")).to_have_text(f"판 {v_hand}", timeout=15000)
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("h2", has_text="합니다!")).to_be_visible()
            check("C: typing in the preview made a new version", True)
            frame.locator(
                "p", has_text="매주 금요일"
            ).dblclick()  # a paragraph of normal weight (a heading is bold already)
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("Control+a")
            frame.locator("#hpe-bar button", has_text="굵게").click()
            page.screenshot(path=str(out / "C2-bold-bar.png"))
            frame.locator("#hpe-bar button", has_text="저장").click()
            expect(page.locator("[data-ver]")).to_have_text(f"판 {v_hand + 1}", timeout=15000)
            with page.expect_download() as dl:
                page.click("[data-download]")
            bold = Path(dl.value.path()).read_text(encoding="utf-8")
            para = next((ln for ln in bold.splitlines() if "매주 금요일" in ln), "")
            plain = para.replace("<b>", "").replace("</b>", "")
            check(
                "C: bold is written into the source",
                "<b>" in para and plain.strip() == "<p>매주 금요일 <i>저녁 9시</i>까지 엽니다.</p>",
                para,
            )
            page.click("[data-undo]")
            expect(page.locator("[data-ver]")).to_have_text(f"판 {v_hand}", timeout=15000)
            with page.expect_download() as dl:
                page.click("[data-download]")
            undone = Path(dl.value.path()).read_bytes()
            expected = CARD.read_bytes().replace(
                "<h2>11월에는<br>야간 개장을 합니다</h2>".encode(),
                "<h2>11월에는<br>야간 개장을 합니다!</h2>".encode(),
            )
            # (with Claude's title change in B, the title line is whatever Claude wrote: compare the other lines)
            keep = [ln for ln in undone.split(b"\n") if "석 달 연속".encode() not in ln]
            want = [ln for ln in expected.split(b"\n") if "석 달 연속".encode() not in ln]
            check(
                "C: after undo the download is the version before the bold",
                keep == want and len(undone.split(b"\n")) == len(expected.split(b"\n")),
            )

            # ── D ─────────────────────────────────────────────────────
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("li", has_text="주말 방문이").click()
            expect(page.locator("[data-picked]")).to_be_visible()
            check("D: the picked element is shown", "<li>" in page.locator("[data-picked-tag]").inner_text())
            check("D: no picture button for a list item", page.locator('[data-op="image"]').is_hidden())
            check("D: no stop button while nothing runs", page.locator("[data-stop]").is_hidden())
            page.screenshot(path=str(out / "D1-picked.png"))

            def op(
                name: str,
            ) -> None:  # press an op button and wait until the next version is drawn and picked again
                before = page.locator("[data-ver]").inner_text()
                page.click(f'[data-op="{name}"]')
                expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=15000)
                if name != "del":
                    expect(page.locator('[data-op="dup"]')).to_be_enabled(timeout=15000)

            errors_before = page.locator(".ev.error").count()
            op("up")  # then, without picking again: duplicate, then delete what is picked (the copy)
            op("dup")
            frame = page.locator("iframe[data-frame]").content_frame
            items = frame.locator("li").all_inner_texts()
            check(
                "D: after up, duplicate works on the same item without picking again",
                items[:2] == ["주말 방문이 62%였습니다"] * 2,
                str(items),
            )
            op("del")
            frame = page.locator("iframe[data-frame]").content_frame
            items = frame.locator("li").all_inner_texts()
            check(
                "D: delete then removes the copy that was picked",
                len(items) == 3
                and items[0] == "주말 방문이 62%였습니다"
                and items[1].startswith("12만 명이 다녀갔습니다"),
                str(items),
            )
            check(
                "D: no 'changed meanwhile' refusal on the way",
                page.locator(".ev.error").count() == errors_before,
            )
            frame.locator("li", has_text="주말 방문이").click()
            op("del")
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("li", has_text="12만 명")).to_be_visible()
            check(
                "D: the deleted item is gone from the preview",
                frame.locator("li", has_text="주말 방문이").count() == 0,
            )

            # bold on a heading that is bold already says so
            frame.locator("h2", has_text="석 달 연속").dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("Control+a")
            frame.locator("#hpe-bar button", has_text="굵게").click()
            hint_text = frame.locator("#hpe-bar .hpe-hint").inner_text()
            check(
                "D: bold on a bold heading explains why nothing changes", "이미 굵게" in hint_text, hint_text
            )
            page.keyboard.press("Escape")

            # typing is kept while another change (as Claude's would) redraws the document
            doc_id = page.url.rsplit("/", 1)[1]
            frame.locator("p", has_text="다음 호는").dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("Control+End")
            page.keyboard.type(" 꼭 보세요")
            src = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_id)
            from html_ppt_editor import htmldoc

            texts = [src[f.inner : f.inner_end] for f in htmldoc.fragments(src)]
            n = texts.index("근거")
            before = page.locator("[data-ver]").inner_text()
            page.evaluate(
                "async ([doc, n]) => fetch(`/docs/${doc}/patch`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({n, old: '근거', new: '근거 자료'})})",
                [doc_id, n],
            )
            page.wait_for_timeout(1500)
            still = (
                frame.locator(".hpe-editing").count() == 1
                and "꼭 보세요" in frame.locator(".hpe-editing").inner_text()
            )
            check("D: typing stays open while another change arrives", still)
            page.keyboard.press("Enter")
            expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=15000)
            page.wait_for_timeout(1500)
            src = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_id)
            check(
                "D: and both changes are in the document",
                "다음 호는 11월 1일에 나옵니다. 꼭 보세요" in src and "근거 자료" in src,
            )

            # the same text changed elsewhere while typing: saving is refused, and the page then shows (and undoes to)
            # the versions the server really has
            def server_v() -> int:
                return page.evaluate(
                    "async (doc) => (await (await fetch(`/docs/${doc}/state`)).json()).v", doc_id
                )

            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("p", has_text="자료: 지어낸 통계").dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("Control+End")
            page.keyboard.type(" X")
            src = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_id)
            texts = [src[f.inner : f.inner_end] for f in htmldoc.fragments(src)]
            n = texts.index("자료: 지어낸 통계")
            page.evaluate(
                "async ([doc, n]) => fetch(`/docs/${doc}/patch`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({n, old: '자료: 지어낸 통계', new: '자료: 지어낸 통계 (다른 탭)'})})",
                [doc_id, n],
            )
            page.wait_for_timeout(1000)
            page.keyboard.press("Enter")  # refused: the text changed under it
            expect(page.locator(".ev.error").last).to_contain_text(
                "그 사이 문서가 바뀌었습니다", timeout=10000
            )
            page.wait_for_timeout(1500)
            frame = page.locator("iframe[data-frame]").content_frame
            shown = page.locator("[data-ver]").inner_text()
            check(
                "D: after a refused save the label is the server's version",
                shown == f"판 {server_v()}" and frame.locator("p", has_text="(다른 탭)").count() == 1,
                f"{shown} vs {server_v()}",
            )
            page.click("[data-undo]")
            page.wait_for_timeout(2500)
            frame = page.locator("iframe[data-frame]").content_frame
            check(
                "D: and an undo then redraws what the server has",
                frame.locator("p", has_text="(다른 탭)").count() == 0
                and page.locator("[data-ver]").inner_text() == f"판 {server_v()}",
                page.locator("[data-ver]").inner_text(),
            )
            check("D: no script errors on the editor page", not page_errors, "; ".join(page_errors))

            # ── E ─────────────────────────────────────────────────────
            swipe_file = Path(data) / "swipe.html"
            swipe_file.write_text(SWIPE, encoding="utf-8")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(swipe_file))
            page.wait_for_url("**/docs/*")
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("section.card").first).to_be_visible()
            page.wait_for_timeout(800)
            f = next(fr for fr in page.frames if "/view/" in fr.url)
            f.evaluate(
                "() => { localStorage.setItem('mode', 'swipe'); const d = document.getElementById('deck'); d.scrollTo({left: 4 * (d.querySelector('.card').offsetWidth + 10), behavior: 'instant'}); }"
            )
            page.wait_for_timeout(
                2500
            )  # the page keeps where the person is, then the next redraw starts there
            page.click('[data-tab="edit"]')
            frame.locator("p", has_text="여기를 고칩니다").dblclick()
            page.keyboard.press("Control+End")
            page.keyboard.type(" (고침)")
            page.keyboard.press("Enter")
            expect(page.locator("[data-ver]")).to_have_text("판 1", timeout=15000)
            positions = []
            for op in (None, "[data-undo]", "[data-redo]"):  # three redraws in a row
                if op:
                    before = page.locator("[data-ver]").inner_text()
                    page.click(op)
                    expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=15000)
                page.wait_for_timeout(2000)
                f = next(fr for fr in page.frames if "/view/" in fr.url)
                positions.append(
                    f.evaluate(
                        "() => [document.getElementById('pos').textContent, document.body.getAttribute('data-mode')]"
                    )
                )
            check(
                "E: after three redraws in a row the deck is still on card 5",
                all(p[0] == "5 / 6" for p in positions),
                str(positions),
            )
            check("E: and in the view mode it saved", all(p[1] == "swipe" for p in positions), str(positions))
            page.click('[data-tab="html"]')
            expect(page.locator("[data-source-text]")).to_be_visible()
            page.click('[data-tab="edit"]')
            page.wait_for_timeout(800)
            f = next(fr for fr in page.frames if "/view/" in fr.url)
            check(
                "S15: switching tabs keeps the card being viewed",
                f.evaluate("() => document.getElementById('pos').textContent") == "5 / 6",
            )
            page.click('[data-width="768"]')
            page.wait_for_timeout(800)
            page.click('[data-width="0"]')
            page.wait_for_timeout(800)
            check(
                "S15b: switching widths keeps the card being viewed",
                f.evaluate("() => document.getElementById('pos').textContent") == "5 / 6",
            )
            page.screenshot(path=str(out / "E1-swipe-restored.png"))

            # ── F ─────────────────────────────────────────────────────
            zpath = Path(data) / "with-picture.zip"
            with zipfile.ZipFile(zpath, "w") as z:
                z.writestr(
                    "deck/index.html",
                    '<!doctype html><html><body><h1>그림 있는 덱</h1><img id="p" src="img/red.png" width="64" alt="빨간 네모"></body></html>',
                )
                z.writestr("deck/img/red.png", PNG_RED)
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(zpath))
            page.wait_for_url("**/docs/*")
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("#p")).to_be_visible()
            page.wait_for_timeout(500)
            width = frame.locator("#p").evaluate("img => img.naturalWidth")
            check("F: the zip's picture shows in the preview", width == 16, f"naturalWidth={width}")
            with page.expect_download() as dl:
                page.click("[data-download]")
            z = zipfile.ZipFile(io.BytesIO(Path(dl.value.path()).read_bytes()))
            check(
                "F: the download is a zip with the picture",
                sorted(z.namelist()) == ["deck/img/red.png", "deck/index.html"],
                str(z.namelist()),
            )
            # put a new picture after the title (그림 넣기)
            red = Path(data) / "red2.png"
            red.write_bytes(PNG_RED)
            page.click('[data-tab="edit"]')
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("h1").click()
            expect(page.locator('[data-op="insert"]')).to_be_enabled()
            before = page.locator("[data-ver]").inner_text()
            with page.expect_file_chooser() as chooser:
                page.click('[data-op="insert"]')
            chooser.value.set_files(str(red))
            expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=15000)
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("h1 + img")).to_be_visible(timeout=10000)
            page.wait_for_timeout(500)
            check(
                "F: a picture put in after the title shows",
                frame.locator("h1 + img").evaluate("img => img.naturalWidth") == 16,
            )
            with page.expect_download() as dl:
                page.click("[data-download]")
            z = zipfile.ZipFile(io.BytesIO(Path(dl.value.path()).read_bytes()))
            added = [n for n in z.namelist() if n.startswith("deck/img/up-")]
            check(
                "F: and is in the downloaded zip",
                len(added) == 1 and added[0].removeprefix("deck/") in z.read("deck/index.html").decode(),
                str(z.namelist()),
            )
            # ── H ─────────────────────────────────────────────────────
            over_file = Path(data) / "overflow.html"
            over_file.write_text(OVERFLOW, encoding="utf-8")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(over_file))
            page.wait_for_url("**/docs/*")
            expect(page.locator("[data-overflow]")).to_be_visible(timeout=8000)
            note = page.locator("[data-overflow]").inner_text()
            check(
                "H: the overflowing card is named on the page",
                "2번째 장" in note and "1번째" not in note and "3번째" not in note,
                note,
            )
            page.screenshot(path=str(out / "H1-overflow.png"))

            # decorations that stick out on purpose are no overflow
            deco_file = Path(data) / "deco.html"
            deco_file.write_text(DECO, encoding="utf-8")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(deco_file))
            page.wait_for_url("**/docs/*")
            page.wait_for_timeout(3500)
            over = page.locator("[data-overflow]")
            check(
                "H: clipped decorations are not called overflow",
                over.is_hidden(),
                over.inner_text() if over.is_visible() else "",
            )
            # text that a box inside the card clips on purpose (scrolling, ellipsis) is no overflow; placed text cut off is
            clip_file = Path(data) / "clipped.html"
            clip_file.write_text(CLIPPED, encoding="utf-8")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(clip_file))
            page.wait_for_url("**/docs/*")
            page.wait_for_timeout(3500)
            note = (
                page.locator("[data-overflow]").inner_text()
                if page.locator("[data-overflow]").is_visible()
                else ""
            )
            check(
                "H: only the card whose placed caption is cut off is named (not scroll boxes or ellipsis)",
                "4번째 장" in note and not any(f"{n}번째 장" in note for n in (1, 2, 3)),
                note,
            )
            # items still flying in when first measured: no overflow once they have settled
            anim_file = Path(data) / "anim.html"
            anim_file.write_text(ANIM, encoding="utf-8")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(anim_file))
            page.wait_for_url("**/docs/*")
            page.wait_for_timeout(4000)
            over = page.locator("[data-overflow]")
            check(
                "H: entry animations leave no false overflow",
                over.is_hidden(),
                over.inner_text() if over.is_visible() else "",
            )
            # a deck that shows one slide at a time: the overflowing slide is named once it has been shown
            hidden_file = Path(data) / "hidden.html"
            hidden_file.write_text(HIDDEN, encoding="utf-8")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(hidden_file))
            page.wait_for_url("**/docs/*")
            hidden_doc = page.url.rsplit("/", 1)[1]
            page.wait_for_timeout(3000)
            frame = page.locator("iframe[data-frame]").content_frame
            page.click('[data-tab="view"]')  # the deck's own buttons work in 미리보기 (in 편집 a click picks)
            frame.locator("#next").click()
            frame.locator("#next").click()
            page.click('[data-tab="edit"]')  # back to 편집: the same slide stays shown
            expect(page.locator("[data-overflow]")).to_be_visible(timeout=8000)
            note = page.locator("[data-overflow]").inner_text()
            check("H: in a one-slide-at-a-time deck the slide is named once shown", "3번째 장" in note, note)
            page.wait_for_timeout(1500)
            meta_check = page.evaluate(
                "async (doc) => { const r = await fetch(`/docs/${doc}/events?once=1`); return (await r.json()).state.v; }",
                hidden_doc,
            )
            check("H: (state readable)", meta_check == 0)
            page.screenshot(path=str(out / "H2-hidden-slide3.png"))

            # ── B2 (with Claude): typing that was never saved goes in before a request is sent ──
            if not args.no_claude:
                page.goto(base + "/")
                page.set_input_files("input[type=file]", str(SLIDES_FILE))
                page.wait_for_url("**/docs/*")
                doc_b2 = page.url.rsplit("/", 1)[1]
                frame = page.locator("iframe[data-frame]").content_frame
                frame.locator("#s6 p").dblclick()
                expect(frame.locator(".hpe-editing")).to_be_visible()
                page.keyboard.press("End")
                page.keyboard.type(" (사내 메신저)")
                page.fill("#ask-text", "슬라이드는 모두 몇 장이야? 고치지 말고 답만 해 줘.")
                page.keyboard.press("Enter")
                expect(page.locator("[data-send]")).to_be_enabled(timeout=180000)
                page.wait_for_timeout(1000)
                evs = page.evaluate(
                    "async (doc) => (await (await fetch(`/docs/${doc}/events?once=1`)).json()).events", doc_b2
                )
                kinds = [e["type"] for e in evs]
                got = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_b2)
                check(
                    "S15: unsaved typing is saved before the request is sent",
                    "#product-retro 채널로 (사내 메신저)" in got
                    and "edit" in kinds
                    and kinds.index("edit") < kinds.index("user"),
                    str(kinds),
                )

            # ── T: tabs, the HTML tab, and typing that was never saved ────
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(SLIDES_FILE))
            page.wait_for_url("**/docs/*")
            doc_t = page.url.rsplit("/", 1)[1]
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("#s3 h2")).to_be_visible()
            frame.locator("#s3 h2").click()  # 편집 is on by default: a click picks
            expect(page.locator("[data-picked]")).to_be_visible()
            page.click('[data-tab="html"]')
            expect(page.locator("[data-source-text]")).to_be_visible()
            page.wait_for_timeout(500)
            sel = page.evaluate(
                "() => { const t = document.querySelector('[data-source-text]'); return t.value.slice(t.selectionStart, t.selectionEnd); }"
            )
            check(
                "S15: the HTML tab selects the picked element's source",
                sel.strip() == "<h2>잘한 점</h2>",
                sel[:80],
            )
            text = page.locator("[data-source-text]").input_value()
            page.locator("[data-source-text]").fill(
                text.replace(
                    "<li>검색 응답 시간을 절반으로 줄였다</li>", "<li>검색 응답 시간을 3분의 1로 줄였다</li>"
                )
            )
            page.click("[data-source-apply]")
            expect(page.locator("[data-source-note]")).to_contain_text("적용했습니다", timeout=10000)
            page.click('[data-tab="edit"]')
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("li", has_text="3분의 1로")).to_be_visible(timeout=10000)
            check("S15: an edit applied in the HTML tab shows in 편집", True)
            got = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_t)
            check(
                "S15: only that line changed in the file",
                got
                == SLIDES_FILE.read_text(encoding="utf-8").replace(
                    "검색 응답 시간을 절반으로 줄였다", "검색 응답 시간을 3분의 1로 줄였다"
                ),
            )
            # changed in the HTML tab and not applied: leaving the tab applies it (Froala/CKEditor do the same)
            page.click('[data-tab="html"]')
            expect(page.locator("[data-source-text]")).to_be_visible()
            page.wait_for_timeout(500)
            text = page.locator("[data-source-text]").input_value()
            page.locator("[data-source-text]").fill(
                text.replace("<li>B2B 요금제 시범 운영</li>", "<li>B2B 요금제 정식 운영</li>")
            )
            page.click('[data-tab="edit"]')
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("li", has_text="정식 운영")).to_be_visible(timeout=10000)
            check("S15: leaving the HTML tab applies what was changed there", True)
            # typed and not saved: (a) download, (c) HTML tab — (b) send is checked in B2 with Claude
            frame.locator("#s5 h2").dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("End")
            page.keyboard.type(" 초안")
            with page.expect_download() as dl:
                page.click("[data-download]")
            check(
                "S15: unsaved typing is in the download",
                "2027 상반기 계획 초안" in Path(dl.value.path()).read_text(encoding="utf-8"),
            )
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("#s6 h1").dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("End")
            page.keyboard.type("!")
            page.click('[data-tab="html"]')
            expect(page.locator("[data-source-text]")).to_have_value(re.compile("감사합니다!"), timeout=10000)
            check("S15: unsaved typing is in the HTML tab", True)
            # the path bar picks a parent (S15a)
            page.click('[data-tab="edit"]')
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("#s2 .kpi b").first.click()
            expect(page.locator("[data-path]")).to_contain_text("div.kpi", timeout=5000)
            path_text = page.locator("[data-path]").inner_text()
            check(
                "S15a: the path bar shows where the picked element is",
                "section.slide" in path_text and "div.kpi" in path_text,
                path_text,
            )
            page.locator("[data-path] .path-step", has_text="section.slide").click()
            expect(page.locator("[data-picked-tag]")).to_have_text("<section>", timeout=5000)
            check(
                "S15a: a step of the path picks that parent", frame.locator("section.hpe-sel#s2").count() == 1
            )
            # device width (S15b)
            page.click('[data-width="390"]')
            box = frame.locator("body").evaluate("b => b.ownerDocument.documentElement.clientWidth")
            check("S15b: the phone width shows the page 390 px wide", box == 390, str(box))
            frame.locator("#s4 h2").click()
            page.keyboard.press("End")
            page.keyboard.type(" (휴대폰에서 고침)")
            page.keyboard.press("Escape")
            frame.locator("#s4 h2").dblclick()
            page.keyboard.press("End")
            page.keyboard.type("!")
            page.click('[data-tab="html"]')
            expect(page.locator("[data-source-text]")).to_have_value(re.compile("아쉬운 점!"), timeout=10000)
            check("S15b: editing still works at phone width", True)
            page.click('[data-width="0"]')
            page.click('[data-tab="edit"]')
            # leaving the editor with unsaved typing: 목록 saves first; a reload asks first
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("#s5 li").first.dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("End")
            page.keyboard.type(" (목록 전에 씀)")
            page.click(".home-link")
            page.wait_for_url(base + "/")
            got = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_t)
            check(
                "S15: 목록 saves unsaved typing before leaving", "추천 기능 정식 출시 (목록 전에 씀)" in got
            )
            page.goto(base + f"/docs/{doc_t}")
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("#s6 p")).to_be_visible()
            frame.locator("#s6 p").dblclick()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.type("x")
            dialogs = []

            def on_dialog(d):
                dialogs.append(d.type)
                d.dismiss()

            page.on("dialog", on_dialog)
            try:
                page.reload(timeout=3000)  # with unsaved typing the browser asks first (dismissed here: stay)
            except Exception:  # noqa: BLE001 - the dismissed dialog keeps the page, so the reload never completes
                pass
            check("S15: a reload with unsaved typing asks first", "beforeunload" in dialogs, str(dialogs))
            page.remove_listener("dialog", on_dialog)
            page.keyboard.press("Escape")
            # 미리보기: the page's own click works (in 편집 a click only picks)
            page.click('[data-tab="view"]')
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("#s3").click()
            check("S15: 미리보기 shows no editing marks", frame.locator(".hpe-sel").count() == 0)
            page.screenshot(path=str(out / "T1-tabs.png"))

            # ── G (only with --real-deck) ─────────────────────────────
            if args.real_deck:
                page.goto(base + "/")
                page.set_input_files("input[type=file]", args.real_deck)
                page.wait_for_url("**/docs/*")
                doc_id = page.url.rsplit("/", 1)[1]
                frame = page.locator("iframe[data-frame]").content_frame
                expect(frame.locator("section.card").first).to_be_visible()
                page.wait_for_timeout(1500)
                page.click('[data-tab="view"]')  # 미리보기: the deck's own buttons and keys work
                if frame.locator(".viewtog").inner_text().strip() == "넘겨보기":
                    frame.locator(".viewtog").click()  # the kit's own button: one card at a time
                page.wait_for_timeout(800)
                frame.locator("section.card").first.click()
                for _ in range(4):
                    page.keyboard.press("ArrowRight")  # the kit's own keys
                    page.wait_for_timeout(500)
                page.wait_for_timeout(2500)
                start_pos = frame.locator("#pos").inner_text()
                first = frame.locator("section.card h1, section.card h2").first.inner_text().split("\n")[0]
                page.evaluate(
                    """async ([doc, text]) => {
                        const st = await (await fetch(`/docs/${doc}/state`)).json();
                        return st.v; }""",
                    [doc_id, first],
                )
                # one change by hand through the API (as the editor page does), then undo and redo: three redraws
                src = page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc_id)
                from html_ppt_editor import htmldoc

                frags = htmldoc.fragments(src)
                n = next(
                    i
                    for i, f in enumerate(frags)
                    if src[f.inner : f.inner_end].strip() and "<" not in src[f.inner : f.inner_end]
                )
                old_text = src[frags[n].inner : frags[n].inner_end]
                page.evaluate(
                    "async ([doc, n, o]) => fetch(`/docs/${doc}/patch`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({n, old: o, new: o + ' '})})",
                    [doc_id, n, old_text],
                )
                seen = []
                for op in (None, "[data-undo]", "[data-redo]"):
                    if op:
                        before = page.locator("[data-ver]").inner_text()
                        page.click(op)
                        expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=15000)
                    page.wait_for_timeout(3000)
                    seen.append(page.locator("iframe[data-frame]").content_frame.locator("#pos").inner_text())
                check(
                    "G: the real deck keeps its card over three redraws",
                    start_pos.startswith("5 /") and all(p == start_pos for p in seen),
                    f"{start_pos} -> {seen}",
                )
                over = page.locator("[data-overflow]")
                # what the deck's own layout overflows is reported as found (a real deck may overflow: not a check)
                print(
                    "info G: overflow on the real deck:",
                    over.inner_text() if over.is_visible() else "none",
                    flush=True,
                )
                page.screenshot(path=str(out / "G1-real-deck-card5.png"))

            page.goto(base + "/")
            page.screenshot(path=str(out / "F1-list.png"))
            # clean up: delete every document made here (with the claude CLI's records of their conversations)
            page.evaluate(
                """async () => { for (const a of document.querySelectorAll('[data-delete]'))
                    await fetch(`/docs/${a.getAttribute('data-delete')}/delete`, {method: 'POST'}); }"""
            )
            page.goto(base + "/")
            check("cleanup: every document deleted", page.locator("[data-delete]").count() == 0)
            browser.close()
    finally:
        server.terminate()
        try:
            server.wait(timeout=10)
        except subprocess.TimeoutExpired:
            server.kill()
        log.close()
        shutil.rmtree(data, ignore_errors=True)
    (out / "ui_check.json").write_text(json.dumps(checks, ensure_ascii=False, indent=1), encoding="utf-8")
    ok = all(c["ok"] for c in checks)
    print("UI CHECK", "PASS" if ok else "FAIL", f"({sum(c['ok'] for c in checks)}/{len(checks)})")
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
