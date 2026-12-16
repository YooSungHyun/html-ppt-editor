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
  F2 a page packed in one file that unpacks itself: it is edited like any other, and the download unpacks itself too
  F3 text that is no block of its own: beside an icon or a list, in a button, in a Marp slide, made by a script; under a
     pane of glass; on a page that catches every click and key; and the other HTML files of a zip, and the way back
Screenshots go to --out. Exit code 0 when every check holds.
usage: uv run python scripts/ui_check.py --out .harness/evidence/S10 [--no-claude]
"""

import argparse
import base64
import io
import json
import os
import re
import shutil
import socket
import struct
import subprocess
import sys
import tempfile
import time
import urllib.request
import zipfile
import zlib
from pathlib import Path

from playwright.sync_api import expect, sync_playwright

ROOT = Path(__file__).resolve().parent.parent
CARD = ROOT / "tests" / "fixtures" / "cardnews.html"
SLIDES_FILE = ROOT / "tests" / "fixtures" / "slides.html"
sys.path.insert(0, str(ROOT / "tests"))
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
PIECES = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>조각 덱</title><style>
body{margin:0;font:20px sans-serif}.slide{width:900px;height:500px;padding:40px;box-sizing:border-box}
.chips{display:flex;gap:16px;margin-bottom:40px}.chip{padding:6px 14px;border:1px solid #888;border-radius:14px}
.card{width:300px;padding:20px;border:1px solid #ccc}
.card .num{display:inline-block;width:28px;height:28px;border-radius:50%;background:#fd9;text-align:center}
.card b,.card small{display:block}
</style></head><body>
<section class="slide">
<div class="chips" id="chips"><span class="chip">계획</span><span class="chip">개발</span><span class="chip">운영</span></div>
<div class="card" id="card"><span class="num">1</span><b>첫 단계</b><small>설명 <em>글</em></small></div>
</section>
</body></html>
"""
# a chart drawn as an svg on a slide that takes no clicks (as a presenting deck's slides): its texts, shapes and groups
# are picked one by one
DRAWING = """<!doctype html>
<html lang="ko"><head><meta charset="utf-8"><title>그림 덱</title><style>
body{margin:0;font:20px sans-serif}.slide{width:900px;height:420px;padding:30px;box-sizing:border-box;pointer-events:none}
.sv{display:block;width:800px;height:270px;background:#0e1b2b}
</style></head><body>
<section class="slide">
<svg viewBox="0 0 1600 540" class="sv" id="chart" role="img" aria-label="차트">
  <line x1="80" y1="490" x2="1545" y2="490" stroke="#888"/>
  <text x="80" y="42" fill="#eef0f3" font-size="24" font-weight="700">누적 CSM 적립액</text>
  <g class="f" id="pill">
    <rect x="430" y="46" width="180" height="50" rx="25" fill="#0e1b2b" stroke="#eef0f3"/><text x="520" y="79" text-anchor="middle" fill="#eef0f3" font-size="24">감독규제</text>
  </g>
  <circle cx="80" cy="380" r="7" fill="#eef0f3"/>
</svg>
</section>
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
    env = dict(os.environ)
    if args.no_claude:  # a made-up key, so that the page is the one of a server with a key of its own
        env["ANTHROPIC_API_KEY"] = "sk-ant-api03-" + "ui-check" * 6
    elif not env.get("ANTHROPIC_API_KEY", "").strip():
        parser.error("ANTHROPIC_API_KEY 를 설정하거나 --no-claude 를 주세요.")
    server = subprocess.Popen(
        [sys.executable, "-m", "html_ppt_editor", "--port", str(port), "--data", data],
        stdout=log, stderr=log, env=env,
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
                    page.locator(".ev.version").last.inner_text().split(" 바뀐 곳")[0] == "판 1",
                    page.locator(".ev.version").last.inner_text(),
                )
                page.evaluate(  # a long chat: more lines than the panel holds (as after a few turns)
                    """() => { const log = document.querySelector('[data-log]'); for (let i = 0; i < 40; i++) {
                    const p = document.createElement('p'); p.className = 'ev note'; p.textContent = '(긴 대화 ' + i + ')'; log.appendChild(p); } }"""
                )
                page.locator(".diff-toggle").last.click()  # 바뀐 곳 보기
                expect(page.locator(".diff").last).to_be_visible()
                box = page.locator(".diff").last.evaluate("d => [d.clientHeight, d.scrollHeight]")
                check(
                    "V2f-B3: in a long chat the 바뀐 곳 box opens to its full height",
                    box[0] >= box[1] - 1 and box[0] > 30,
                    str(box),
                )
                check(
                    "S20: 바뀐 곳 보기 shows the old and the new title line",
                    "늘었습니다"
                    in " ".join(page.locator(".diff").last.locator(".diff-old").all_inner_texts())
                    and "올랐습니다"
                    in " ".join(page.locator(".diff").last.locator(".diff-new").all_inner_texts()),
                    page.locator(".diff").last.inner_text()[:300],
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
            page.click('[data-cmd="save"]')  # the toolbar's 저장 (Enter now splits the block)
            expect(page.locator("[data-ver]")).to_have_text(f"판 {v_hand}", timeout=15000)
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("h2", has_text="합니다!")).to_be_visible()
            check("C: typing in the preview made a new version", True)
            frame.locator(
                "p", has_text="매주 금요일"
            ).dblclick()  # a paragraph of normal weight (a heading is bold already)
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.keyboard.press("Control+a")
            page.click('[data-cmd="bold"]')
            page.screenshot(path=str(out / "C2-bold-bar.png"))
            page.click('[data-cmd="save"]')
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
            expect(page.locator("[data-picked-tag]")).to_have_text("<li>", timeout=10000)  # (C's undo may still be drawing)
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
                # (the new version loads behind the preview shown and takes its place when ready)
                now = page.locator("[data-ver]").inner_text().split()[-1]
                expect(page.locator(f'iframe[data-frame][data-ready="{now}"]')).to_be_attached(timeout=15000)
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
            page.click('[data-cmd="bold"]')
            page.wait_for_timeout(300)
            hint_text = page.locator("[data-toolbar-note]").inner_text()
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
            page.click('[data-cmd="save"]')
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
            page.click('[data-cmd="save"]')  # refused: the text changed under it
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
            frame.locator("p", has_text="여기를 고칩니다").click()
            page.keyboard.press("Control+End")
            page.keyboard.type(" (고침)")
            page.click('[data-cmd="save"]')
            expect(page.locator("[data-ver]")).to_have_text("판 1", timeout=15000)
            positions = []
            for op in (
                "[data-undo]",
                "[data-redo]",
                "[data-undo]",
            ):  # three redraws in a row (a save of one's own typing draws nothing)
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
            page.click("[data-insert] summary")  # 삽입 ▾ → 그림…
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
            # ── F2 ────────────────────────────────────────────────────
            from bundles import make_bundle

            pic, code = "11111111-2222-4333-8444-555555555555", "66666666-7777-4888-8999-aaaaaaaaaaaa"
            packed = Path(data) / "packed.html"
            packed.write_text(
                make_bundle(
                    '<!DOCTYPE html>\n<html lang="ko"><head><meta charset="utf-8"><title>묶음 덱</title></head><body>\n'
                    f'<section><h1>묶인 제목</h1><img src="{pic}" width="64"></section>\n<section><h2>둘째 장</h2></section>\n'
                    f'<script src="{code}" crossorigin="anonymous"></script>\n</body></html>\n',
                    {
                        pic: ("image/png", PNG_RED, False),
                        code: ("text/javascript", b"document.body.dataset.ran = window.__resources.red;", True),
                    },
                    resources=[("red", pic)],
                ),
                encoding="utf-8",
            )
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(packed))
            page.wait_for_url("**/docs/*")
            expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(500)
            check(
                "F2: a packed page is drawn with its picture and its script",
                frame.locator("img").evaluate("img => img.naturalWidth") == 16
                and frame.locator("body").get_attribute("data-ran") == pic
                and page.locator("[data-missing]").is_hidden(),
            )
            before = page.locator("[data-ver]").inner_text()
            frame.locator("h1").click()
            page.keyboard.press("End")
            page.keyboard.type(" 고침")
            page.click('[data-cmd="save"]')
            expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=15000)
            with page.expect_download() as dl:
                page.click("[data-download]")
            got = Path(data) / "packed-edited.html"
            got.write_bytes(Path(dl.value.path()).read_bytes())
            check(
                "F2: only the typed letters differ in the download",
                got.read_text("utf-8") == packed.read_text("utf-8").replace("묶인 제목", "묶인 제목 고침"),
            )
            alone = page.context.new_page()
            alone.goto(got.as_uri())
            expect(alone.locator("h1")).to_have_text("묶인 제목 고침")
            check("F2: and it unpacks itself when it is opened", alone.locator("section").count() == 2)
            alone.close()
            # ── F3 ────────────────────────────────────────────────────
            icon = '<svg width="16" height="16"><circle cx="8" cy="8" r="6"/></svg>'
            hard = {
                "loose": f'<section><h1>{icon} 아이콘 제목</h1><ul><li>윗 항목<ul><li>안쪽</li></ul></li></ul></section>',
                "button": "<section><button onclick=\"document.title='눌림'\">단추 글</button></section>",
                "marp": '<div class="marpit">' + "".join(
                    f'<svg data-marpit-svg viewBox="0 0 640 360"><foreignObject width="640" height="360"><section><h1>마프 {n}</h1></section></foreignObject></svg>'
                    for n in (1, 2)) + "</div>",
                "made": '<div id="d"></div><script>const s=[{t:"배열 제목"},{t:"둘째 제목"}];'
                        'd.innerHTML=s.map(x=>`<section><h1>${x.t}</h1></section>`).join("")</script>',
                "glass": '<section><h1>덮인 제목</h1></section><div style="position:fixed;inset:0;z-index:9"></div>',
                "catch": "<section><h1>가로챈 제목</h1></section><script>['click','mousedown','keydown','selectstart'].forEach("
                         "t=>addEventListener(t,e=>{e.preventDefault();e.stopImmediatePropagation()},true))</script>",
            }  # fmt: skip
            spots = [
                ("loose", "아이콘 제목"), ("loose", "윗 항목"), ("button", "단추 글"), ("marp", "마프 1"),
                ("made", "둘째 제목"), ("glass", "덮인 제목"), ("catch", "가로챈 제목"),
            ]  # fmt: skip

            def click_text(words):
                # a person's click on the last letters of a text (a locator's click would look for an element of its own)
                fr = next(x for x in page.frames if "/view/" in x.url and x.parent_frame == page.main_frame)
                at = fr.evaluate(
                    """(words) => { const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
                    for (let n; (n = w.nextNode());) { const i = n.data.indexOf(words);
                      if (i < 0 || n.parentElement.closest('script,style')) continue;
                      const r = document.createRange(); r.setStart(n, i); r.setEnd(n, i + words.length);
                      const q = r.getBoundingClientRect(); return [q.right - 3, q.top + q.height / 2]; } }""",
                    words,
                )
                box = page.locator("iframe[data-frame]").bounding_box()
                page.mouse.click(box["x"] + at[0], box["y"] + at[1])

            for name, words in spots:
                one = Path(data) / f"hard-{name}.html"
                one.write_text(
                    f'<!doctype html><html><head><meta charset="utf-8"><title>{name}</title></head><body>{hard[name]}</body></html>',
                    encoding="utf-8",
                )
                page.goto(base + "/")
                page.set_input_files("input[type=file]", str(one))
                page.wait_for_url("**/docs/*")
                expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
                page.wait_for_timeout(300)
                click_text(words)
                expect(page.locator("iframe[data-frame]").content_frame.locator(".hpe-editing")).to_be_attached(timeout=5000)
                page.keyboard.press("End")
                page.keyboard.type(" 새 글", delay=10)
                page.click('[data-cmd="save"]')
                expect(page.locator("[data-ver]")).to_have_text("판 1", timeout=15000)
                page.wait_for_timeout(600)
                doc_url = page.url
                took = page.evaluate("async (u) => await (await fetch(u + '/download')).text()", doc_url)
                seen_now = page.locator("iframe[data-frame]").content_frame.locator("body").inner_text()
                check(
                    f"F3: {name}: '{words}' is typed in where it stands, and nothing else changes",
                    took == one.read_text("utf-8").replace(words, words + " 새 글") and words + " 새 글" in seen_now,
                    seen_now[:80],
                )
                if name == "marp":
                    check("F3: the slides of a Marp deck are counted", page.locator("[data-slide-at]").inner_text() == "1 / 2")
            pages_zip = Path(data) / "pages.zip"
            with zipfile.ZipFile(pages_zip, "w") as z:
                z.writestr("index.html", '<html><body><h1>목차</h1><iframe src="slides/1.html"></iframe></body></html>')
                z.writestr("slides/1.html", "<html><body><h1>첫 파일</h1></body></html>")
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(pages_zip))
            page.wait_for_url("**/docs/*")
            expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
            with page.expect_navigation():
                page.select_option("[data-page]", "slides/1.html")
            expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
            page.wait_for_timeout(300)
            click_text("첫 파일")
            page.keyboard.press("End")
            page.keyboard.type(" 고침")
            doc_url = page.url
            page.click(".home-link")  # 뒤로가기: what is being typed is saved first
            page.wait_for_url(base + "/")
            check("F3: 뒤로가기 goes to the list", page.locator("h1").inner_text() == "HTML 고치기")
            page.goto(doc_url)
            expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
            with page.expect_navigation():
                page.select_option("[data-page]", "index.html")
            inner = page.locator("iframe[data-frame]").content_frame.locator("iframe").content_frame
            expect(inner.locator("h1")).to_have_text("첫 파일 고침", timeout=15000)
            check("F3: another file of the zip was edited, and the index shows it in its frame", True)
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
            page.wait_for_timeout(300)  # a person does not reload within the same instant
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

            # ── N: typing as in Namo — the toolbar, Enter / Backspace, and acting on elements after typing ──
            from html_ppt_editor import htmldoc as hd

            def view():
                return next(fr for fr in page.frames if "/view/" in fr.url)

            def upload(path):
                page.goto(base + "/")
                page.set_input_files("input[type=file]", str(path))
                page.wait_for_url("**/docs/*")
                expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(
                    timeout=15000
                )  # the bridge listens
                page.wait_for_timeout(300)
                return page.url.rsplit("/", 1)[1], page.locator("iframe[data-frame]").content_frame

            def source(doc):
                return page.evaluate("async (doc) => (await fetch(`/docs/${doc}/download`)).text()", doc)

            def wait_source(doc, pred, what, timeout=15.0):
                end = time.time() + timeout
                got = source(doc)
                while not pred(got) and time.time() < end:
                    page.wait_for_timeout(250)
                    got = source(doc)
                return got

            def select_text(needle):
                ok = view().evaluate(
                    """(needle) => { const el = document.querySelector('.hpe-editing'); if (!el) return false;
                    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n;
                    while ((n = w.nextNode())) { const i = n.data.indexOf(needle); if (i >= 0) { const r = document.createRange();
                    r.setStart(n, i); r.setEnd(n, i + needle.length); const s = getSelection(); s.removeAllRanges(); s.addRange(r); return true; } }
                    return false; }""",
                    needle,
                )
                page.wait_for_timeout(150)
                return ok

            def caret_after(needle):
                view().evaluate(
                    """(needle) => { const el = document.querySelector('.hpe-editing');
                    const w = document.createTreeWalker(el, NodeFilter.SHOW_TEXT); let n;
                    while ((n = w.nextNode())) { const i = n.data.indexOf(needle); if (i >= 0) { const r = document.createRange();
                    r.setStart(n, i + needle.length); r.collapse(true); const s = getSelection(); s.removeAllRanges(); s.addRange(r); return; } } }""",
                    needle,
                )
                page.wait_for_timeout(100)

            def server_label(doc):
                return page.evaluate(
                    "async (doc) => (await (await fetch(`/docs/${doc}/state`)).json()).v", doc
                )

            # N1 one click types (no double click); the toolbar's colour, link, alignment, paragraph style, typeface
            slides_src = SLIDES_FILE.read_text(encoding="utf-8")
            doc_n, frame = upload(SLIDES_FILE)
            frame.locator("#s6 p").click()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            try:  # (the panel is told by a message after the text opens: wait for it rather than read at once)
                expect(page.locator("[data-picked-tag]")).to_have_text("<p>", timeout=5000)
            except AssertionError:
                pass
            n1_tag = page.locator("[data-picked-tag]").inner_text()
            n1_open = view().evaluate(
                "() => { const e = document.querySelector('.hpe-editing'); return e ? e.tagName + ':' + e.textContent.slice(0, 20) : null; }"
            )
            check(
                "S16: one click opens the text and picks its block",
                n1_tag == "<p>",
                f"picked {n1_tag!r}, open {n1_open!r}, slide {page.inner_text('[data-slide-at]')!r}",
            )
            page.keyboard.press("End")
            page.keyboard.type(" 로 보내 주세요")
            select_text("product-retro")
            page.locator('input[data-cmd="foreColor"]').fill("#1a7f37")
            select_text("질문은")
            page.once("dialog", lambda d: d.accept("https://example.com/q?a=1&b=2"))
            page.click('[data-cmd="link"]')
            page.click('[data-cmd="align"][data-value="center"]')
            select_text("보내 주세요")
            page.select_option('[data-cmd="fontName"]', "Pretendard")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_n, lambda t: "보내 주세요" in t and "text-align" in t, "N1")
            line = next((ln for ln in got.splitlines() if "보내 주세요" in ln), "")
            check(
                "S16: colour, link, alignment and the document's typeface are written as such",
                line.strip()
                == '<p style="text-align: center"><a href="https://example.com/q?a=1&amp;b=2">질문은</a> #<span style="color: #1a7f37">product-retro</span> 채널로 로 <span style="font-family: Pretendard">보내 주세요</span></p>',
                line,
            )
            check(
                "S16: and nothing else in the file changed",
                got.replace(line, "") == slides_src.replace("  <p>질문은 #product-retro 채널로</p>", ""),
            )
            # 서식 지우기 takes exactly that span off; 제목 2; Shift+Enter
            frame.locator("#s6 p").click()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            select_text("product-retro")
            page.click('[data-cmd="removeFormat"]')
            page.click('[data-cmd="save"]')
            got = wait_source(doc_n, lambda t: "#product-retro 채널로" in t, "removeFormat")
            check(
                "S16: 서식 지우기 removes exactly that span",
                "#product-retro 채널로" in got and 'font-family: Pretendard">보내 주세요' in got,
            )
            frame.locator("#s4 h2").click()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            page.select_option('[data-cmd="block"]', "h3")
            page.keyboard.press("End")
            page.keyboard.press("Shift+Enter")
            page.keyboard.type("둘째 줄")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_n, lambda t: "둘째 줄" in t, "h3")
            check(
                "S16: 문단 형식 changes the tag; Shift+Enter writes a <br>",
                "<h3>아쉬운 점<br>둘째 줄</h3>" in got,
                next((ln for ln in got.splitlines() if "둘째 줄" in ln), ""),
            )
            # Ctrl+Z outside a text: the previous version
            v_before = server_label(doc_n)
            frame.locator("#s4").click(
                position={"x": 6, "y": 6}
            )  # the slide itself: picks it, closes the text
            page.keyboard.press("Control+z")
            expect(page.locator("[data-ver]")).not_to_have_text(f"판 {v_before}", timeout=10000)
            check("S16: Ctrl+Z outside a text undoes the last version", "<h2>아쉬운 점</h2>" in source(doc_n))

            # N2 at human speed, nothing awaited, on a deck with data: fonts: End, Enter, type, Enter, type
            card_src = CARD.read_text(encoding="utf-8")
            doc_c, frame = upload(CARD)
            frame.locator("p", has_text="다음 호는").click()
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            page.keyboard.type("둘째 문단", delay=50)
            page.keyboard.press("Enter")
            page.keyboard.type("셋째", delay=50)
            page.click('[data-cmd="save"]')
            got = wait_source(doc_c, lambda t: "<p>셋째</p>" in t and "<p>둘째 문단</p>" in t, "N2")
            indent = next(ln for ln in card_src.splitlines() if "다음 호는" in ln).split("<p>")[0]
            want = card_src.replace(
                "<p>다음 호는 11월 1일에 나옵니다.</p>",
                f"<p>다음 호는 11월 1일에 나옵니다.</p>\n{indent}<p>둘째 문단</p>\n{indent}<p>셋째</p>",
            )
            check(
                "S16: keys typed right after Enter land in order in the new paragraphs; every other byte the same",
                got == want,
            )
            counts = []
            for _ in range(4):
                if source(doc_c) == card_src:
                    break
                before = page.locator("[data-ver]").inner_text()
                page.click("[data-undo]")
                expect(page.locator("[data-ver]")).not_to_have_text(before, timeout=10000)
                page.wait_for_timeout(300)
                now = source(doc_c)
                counts.append(now.count("<p>둘째") + now.count("<p>셋째"))
            check(
                "S16: 되돌리기 takes back one split at a time",
                source(doc_c) == card_src
                and len(counts) >= 2
                and all(a - b <= 1 for a, b in zip([2] + counts, counts, strict=False)),
                str(counts),
            )

            # N3 a table cell: Enter is a line break; Enter in the middle then Ctrl+Z; Backspace joins; Hangul Enter
            table_file = Path(data) / "table.html"
            table_src = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>표</title></head><body>\n<h2>분기 실적</h2>\n'
                "<table>\n  <tr><th>분기</th><th>매출</th></tr>\n  <tr><td>1분기</td><td>120</td></tr>\n</table>\n"
                "<p>표 아래 문단입니다.</p>\n</body></html>\n"
            )
            table_file.write_text(table_src, encoding="utf-8")
            doc_t2, frame = upload(table_file)
            frame.locator("td", has_text="1분기").click()
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            page.keyboard.type("(잠정)")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_t2, lambda t: "(잠정)" in t, "cell")
            check(
                "S16: Enter in a table cell is a line break; the row keeps its cells",
                "<tr><td>1분기<br>(잠정)</td><td>120</td></tr>" in got,
            )
            frame.locator("p", has_text="표 아래").click()
            caret_after("표 아래")
            page.keyboard.press("Enter")
            page.keyboard.press("Control+z")
            got = wait_source(
                doc_t2,
                lambda t: "<p>표 아래 문단입니다.</p>" in t and t.count("<p>") == 1,
                "enter-undo",
                timeout=10,
            )
            check(
                "S16: Enter then Ctrl+Z at once: the paragraph is whole again",
                "<p>표 아래 문단입니다.</p>" in got and got.count("<p>") == 1,
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("p", has_text="표 아래").click()
            caret_after("표 아래")
            page.keyboard.press("Enter")
            wait_source(doc_t2, lambda t: t.count("<p>") == 2, "split")
            page.keyboard.press("Backspace")  # the caret is at the start of the new paragraph
            page.click('[data-cmd="save"]')
            got = wait_source(doc_t2, lambda t: t.count("<p>") == 1, "join")
            check(
                "S16: Backspace at the start of a paragraph joins it to the one before",
                "<p>표 아래 문단입니다.</p>" in got and got.count("<p>") == 1,
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("p", has_text="표 아래").click()
            caret_after("표 아래")
            made = view().evaluate(
                """() => { const el = document.querySelector('.hpe-editing');
                el.dispatchEvent(new KeyboardEvent('keydown', {key: 'Enter', keyCode: 229, isComposing: true, bubbles: true, cancelable: true}));
                return document.querySelectorAll('[data-hpe-y]').length; }"""
            )
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)
            after = view().evaluate("() => document.querySelectorAll('[data-hpe-y]').length")
            check(
                "S16: an Enter while a Hangul syllable is composed does not split; the next Enter does, once",
                made == 0 and after == 1,
                f"{made} {after}",
            )
            page.keyboard.press("Escape")

            # N4 acting on elements after typing: path bar, then 위로; a paragraph below the split point, then 삭제
            doc_m, frame = upload(SLIDES_FILE)
            frame.locator("#s3 li").first.click()
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            page.keyboard.type("둘째")
            page.locator("[data-path] .path-step", has_text="section.slide").click()
            page.wait_for_timeout(2500)
            check(
                "S15a/S16: after typing, the path bar's section stays picked",
                page.locator("[data-picked-tag]").inner_text() == "<section>",
                page.locator("[data-picked-tag]").inner_text(),
            )
            page.click('[data-op="up"]')
            got = wait_source(doc_m, lambda t: t.index('id="s3"') < t.index('id="s2"'), "up")
            check(
                "S16: the section moved, with the split and the typing",
                "<li>온보딩 단계를 5단계에서 3단계로 줄였다</li>\n    <li>둘째</li>" in got
                and got.index('id="s3"') < got.index('id="s2"'),
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("#s6 p").click()
            expect(page.locator("[data-picked-tag]")).to_have_text("<p>", timeout=5000)
            before = source(doc_m)
            page.click('[data-op="del"]')
            got = wait_source(doc_m, lambda t: "질문은" not in t, "del")
            check(
                "S16: a paragraph below the split point is deleted, and only it",
                got == before.replace("  <p>질문은 #product-retro 채널로</p>\n", ""),
            )
            # typed, then (unsaved) the path bar's parent, then 아래로: the section moves, the typing is kept
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("#s4 h2").click()
            page.keyboard.press("End")
            page.keyboard.type("!")
            page.locator("[data-path] .path-step", has_text="section.slide").click()
            page.wait_for_timeout(2500)
            check(
                "S15a: typed, then a path step: seconds later the panel still says <section>",
                page.locator("[data-picked-tag]").inner_text() == "<section>",
            )
            page.click('[data-op="down"]')
            got = wait_source(
                doc_m, lambda t: "아쉬운 점!" in t and t.index('id="s4"') > t.index('id="s5"'), "down"
            )
            check(
                "S15a: and 아래로 moves the section, with the typing",
                "<h2>아쉬운 점!</h2>" in got and got.index('id="s4"') > got.index('id="s5"'),
            )

            # N5 a version made elsewhere while typing: the pick is found again by its fingerprint (or the action asks)
            doc_f, frame = upload(SLIDES_FILE)
            frame.locator("li", has_text="결제 오류").click()
            page.keyboard.press("End")
            page.keyboard.type(" (확인)")
            now = source(doc_f)
            k_h, e_h = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "h2" and "핵심 지표" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/element`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, op: 'dup'})})",
                [doc_f, k_h, e_h.key],
            )
            page.wait_for_timeout(800)
            before = source(doc_f)
            page.click('[data-op="del"]')
            got = wait_source(doc_f, lambda t: "결제 오류" not in t, "del-after-foreign", timeout=10)
            asked = page.locator(".ev.error", has_text="다시 골라").count() > 0
            saved = before.replace(
                "<li>결제 오류가 두 번 났다</li>", "<li>결제 오류가 두 번 났다 (확인)</li>"
            )
            check(
                "S16: after a version from elsewhere, 삭제 deletes the typed item or asks to pick again — nothing else",
                got == saved.replace("    <li>결제 오류가 두 번 났다 (확인)</li>\n", "")
                or (asked and "결제 오류" in got and got.count("<h2>핵심 지표</h2>") == 2),
            )

            # N6 a text only clicked holds nothing back: a version made through the API is drawn within 3 s; a reload does not ask
            doc_q, frame = upload(SLIDES_FILE)
            frame.locator("#s1 h1").click()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            now = source(doc_q)
            k_p, e_p = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "p" and "질문은" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '질문은 메일로'})})",
                [doc_q, k_p, e_p.key],
            )
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("p", has_text="질문은 메일로")).to_be_visible(timeout=3000)
            check(
                "S15: a text only clicked does not hold back a version made elsewhere",
                page.locator("[data-ver]").inner_text() == f"판 {server_label(doc_q)}",
            )
            frame.locator("#s1 p").click()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            asked_reload = []
            page.once("dialog", lambda d: (asked_reload.append(d.type), d.dismiss()))
            page.reload()
            page.wait_for_timeout(800)
            check("S15: a reload with a text only clicked does not ask", not asked_reload, str(asked_reload))
            # a line changed in the HTML tab and not applied, then 목록: it is in the file
            page.click('[data-tab="html"]')
            expect(page.locator("[data-source-text]")).to_be_visible()
            page.wait_for_timeout(500)
            text_now = page.locator("[data-source-text]").input_value()
            page.locator("[data-source-text]").fill(
                text_now.replace("<li>웹 버전 리뉴얼</li>", "<li>웹 버전 전면 리뉴얼</li>")
            )
            page.click(".home-link")
            page.wait_for_url(base + "/")
            check(
                "S15: a line changed in the HTML tab and not applied is in the file after 목록",
                "<li>웹 버전 전면 리뉴얼</li>" in source(doc_q),
            )
            page.screenshot(path=str(out / "N-toolbar.png"))

            # ── P: properties (속성) — right-click menu, picture double-click, each a start tag only ──
            dot = "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
            props_src = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>속성</title></head><body>\n'
                "<h2>속성 시험</h2>\n<p>첫 문단입니다.</p>\n"
                '<p>자세한 내용은 <a href="https://old.example.com/">이전 주소</a>에 있습니다.</p>\n'
                "<ul>\n  <li>하나</li>\n  <li>둘</li>\n</ul>\n"
                "<table>\n  <tr><td>칸</td><td>값</td></tr>\n</table>\n"
                f'<p><img src="{dot}" alt="점" width="60" height="60"></p>\n</body></html>\n'
            )
            props_file = Path(data) / "props.html"
            props_file.write_text(props_src, encoding="utf-8")
            doc_p, frame = upload(props_file)
            frame.locator("p", has_text="첫 문단").click()
            page.keyboard.press("End")
            page.keyboard.type(" 덧붙임")
            frame.locator("p", has_text="첫 문단").click(button="right")  # typed, not saved, then right-click
            expect(page.locator("[data-menu]")).to_be_visible(timeout=5000)
            page.screenshot(path=str(out / "P1-menu.png"))
            page.click('[data-menu-do="props"]')
            expect(page.locator("[data-props]")).to_be_visible()
            page.select_option("#p-align", "center")
            page.select_option("#p-lh", "1.6")
            page.click('[data-props] button[type="submit"]')
            want = props_src.replace(
                "<p>첫 문단입니다.</p>",
                '<p style="text-align: center; line-height: 1.6">첫 문단입니다. 덧붙임</p>',
            )
            got = wait_source(doc_p, lambda t: "line-height" in t, "props")
            check(
                "S17: typed then right-click → 속성 → align + line height: the typing and the style, nothing else",
                got == want,
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("img").dblclick()
            expect(page.locator("#p-w")).to_be_visible(timeout=5000)
            page.screenshot(path=str(out / "P2-picture-props.png"))
            page.fill("#p-w", "50%")
            page.fill("#p-h", "auto")
            page.fill("#p-alt", "빨간 점")
            page.click('[data-props] button[type="submit"]')
            want = want.replace(
                'alt="점" width="60" height="60">',
                'alt="빨간 점" width="60" height="60" style="width: 50%; height: auto">',
            )
            got = wait_source(doc_p, lambda t: "빨간 점" in t, "img")
            check("S17: double-click a picture → width 50% and alt text, in its start tag only", got == want)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("a", has_text="이전 주소").click(button="right")
            expect(page.locator("[data-menu]")).to_be_visible(timeout=5000)
            page.click('[data-menu-do="props"]')
            page.fill("#p-href", "https://new.example.com/")
            page.click('[data-props] button[type="submit"]')
            want = want.replace('href="https://old.example.com/"', 'href="https://new.example.com/"')
            got = wait_source(doc_p, lambda t: "new.example.com" in t, "href")
            check("S17: a link's address", got == want)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("li", has_text="하나").click()
            page.locator("[data-path] .path-step", has_text="ul").click()
            expect(page.locator("[data-picked-tag]")).to_have_text("<ul>", timeout=5000)
            page.click('[data-op="props"]')
            page.select_option("#p-list", "ol")
            page.click('[data-props] button[type="submit"]')
            want = want.replace(
                "<ul>\n  <li>하나</li>\n  <li>둘</li>\n</ul>", "<ol>\n  <li>하나</li>\n  <li>둘</li>\n</ol>"
            )
            got = wait_source(doc_p, lambda t: "<ol>" in t, "list")
            check("S17: a bulleted list becomes a numbered one (the tag names only)", got == want)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("td", has_text="칸").click()
            page.click('[data-op="props"]')
            page.select_option("#p-va", "middle")
            page.click('[data-props] button[type="submit"]')
            want = want.replace("<td>칸</td>", '<td style="vertical-align: middle">칸</td>')
            got = wait_source(doc_p, lambda t: "vertical-align" in t, "cell")
            check("S17: a table cell's vertical alignment", got == want)
            evs = page.evaluate(
                "async (doc) => (await (await fetch(`/docs/${doc}/events?once=1`)).json()).events", doc_p
            )
            versions = [e for e in evs if e["type"] == "version"]
            check(
                "S17: one version for the typing and one for each property change",
                len(versions) == 6,
                str(len(versions)),
            )

            # ── I: the insert menu (삽입) — typed then inserted; a table, a list, a paragraph typed into ──
            ins_src = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>넣기</title></head><body>\n'
                "<h2>넣기 시험</h2>\n<p>첫 문단</p>\n<p>둘째 문단</p>\n</body></html>\n"
            )
            ins_file = Path(data) / "insert.html"
            ins_file.write_text(ins_src, encoding="utf-8")
            doc_i, frame = upload(ins_file)
            frame.locator("p", has_text="첫 문단").click()
            page.keyboard.press("End")
            page.keyboard.type(" (씀)")
            page.click("[data-insert] summary")
            page.click('[data-ins="hr"]')
            want = ins_src.replace("<p>첫 문단</p>\n", "<p>첫 문단 (씀)</p>\n<hr>\n")
            got = wait_source(doc_i, lambda t: "<hr>" in t, "hr")
            check(
                "S18: typed, then (unsaved) 삽입 → 가로줄: the typing and the line are both in the file",
                got == want,
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("h2").click()
            page.click("[data-insert] summary")
            page.fill("[data-ins-rows]", "2")
            page.fill("[data-ins-cols]", "3")
            page.click('[data-ins="table"]')
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("td.hpe-editing")).to_be_visible(timeout=10000)
            page.screenshot(path=str(out / "I1-table.png"))
            page.keyboard.type("가")
            page.keyboard.press("Tab")
            page.keyboard.type("나")
            page.click('[data-cmd="save"]')
            row = "<tr><td>가</td><td>나</td><td></td></tr>"
            want = want.replace(
                "<h2>넣기 시험</h2>\n",
                '<h2>넣기 시험</h2>\n<table border="1" cellpadding="6" style="border-collapse: collapse; width: 100%">\n'
                f"  {row}\n  <tr><td></td><td></td><td></td></tr>\n</table>\n",
            )
            got = wait_source(doc_i, lambda t: "<td>나</td>" in t, "table")
            check(
                "S18: a 2×3 table after the heading; its first cell opens for typing, Tab goes to the next",
                got == want,
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("p", has_text="둘째 문단").click()
            page.click("[data-insert] summary")
            page.click('[data-ins="ol"]')
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("li.hpe-editing")).to_be_visible(timeout=10000)
            page.keyboard.type("항목 하나")
            page.keyboard.press("Enter")
            page.keyboard.type("항목 둘")
            page.click('[data-cmd="save"]')
            want = want.replace(
                "<p>둘째 문단</p>\n",
                "<p>둘째 문단</p>\n<ol>\n  <li>항목 하나</li>\n  <li>항목 둘</li>\n</ol>\n",
            )
            got = wait_source(doc_i, lambda t: "항목 둘" in t, "list")
            check("S18: a numbered list, typed into (Enter makes the next item)", got == want)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("p", has_text="둘째 문단").click()
            page.click("[data-insert] summary")
            page.click('[data-ins="p"]')
            frame = page.locator("iframe[data-frame]").content_frame
            # (the paragraph clicked to pick was open too: wait for the new, empty one to be the open one)
            expect(frame.locator("p.hpe-editing").filter(has_not_text="둘째")).to_be_visible(timeout=10000)
            page.keyboard.type("새로 쓴 문단")
            page.click('[data-cmd="save"]')
            want = want.replace("<p>둘째 문단</p>\n", "<p>둘째 문단</p>\n<p>새로 쓴 문단</p>\n")
            got = wait_source(doc_i, lambda t: "새로 쓴 문단" in t, "p")
            check(
                "S18: a new paragraph opens for typing and is written where it was put",
                got == want,
                repr(got[got.find("<p>둘째") : got.find("</ol>")]),
            )

            # ── R: table rows and columns — typed in a cell, then (unsaved) a row; a column in and out ──
            tbl_src = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>표</title></head><body>\n<table border="1">\n'
                "  <thead>\n    <tr><th>분기</th><th>매출</th></tr>\n  </thead>\n  <tbody>\n    <tr><td>1분기</td><td>120</td></tr>\n"
                "  </tbody>\n</table>\n</body></html>\n"
            )
            tbl_file = Path(data) / "rows.html"
            tbl_file.write_text(tbl_src, encoding="utf-8")
            doc_r, frame = upload(tbl_file)
            frame.locator("td", has_text="1분기").click()
            page.keyboard.press("End")
            page.keyboard.type(" (잠정)")
            expect(page.locator("[data-table-ops]")).to_be_visible()
            page.click('[data-tbl="row_below"]')
            want = tbl_src.replace(
                "    <tr><td>1분기</td><td>120</td></tr>\n",
                "    <tr><td>1분기 (잠정)</td><td>120</td></tr>\n    <tr><td></td><td></td></tr>\n",
            )
            got = wait_source(doc_r, lambda t: t.count("<tr>") == 3, "row")
            check(
                "S19: typed in a cell, then (unsaved) 행 아래에: the typing is kept and a row is added",
                got == want,
            )
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("td", has_text="120").click()
            page.click('[data-tbl="col_right"]')
            got = wait_source(doc_r, lambda t: "<th>매출</th><th></th>" in t, "col")
            with_col = (
                want.replace("<th>매출</th>", "<th>매출</th><th></th>")
                .replace("<td>120</td>", "<td>120</td><td></td>")
                .replace("<tr><td></td><td></td></tr>", "<tr><td></td><td></td><td></td></tr>")
            )
            check("S19: a column to the right: <th> in the head, <td> in the body", got == with_col)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("th", has_text="매출").click()
            page.click('[data-tbl="col_del"]')
            got = wait_source(doc_r, lambda t: "매출" not in t, "col_del")
            check(
                "S19: and a column deleted",
                got
                == with_col.replace("<th>매출</th>", "")
                .replace("<td>120</td>", "")
                .replace("<tr><td></td><td></td><td></td></tr>", "<tr><td></td><td></td></tr>"),
            )

            # ── W: a version made elsewhere while the person types (V2f B1), two formats in a row (B2) ──
            doc_w, frame = upload(SLIDES_FILE)
            frame.locator("#s6 p").click()
            page.keyboard.press("End")
            page.keyboard.type(" 하나")
            now = source(doc_w)
            k1, e1 = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "p" and "제품팀" in now[e.start : e.end]
            )
            page.evaluate(  # another tab saves an edit elsewhere
                "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '제품팀 · 2026년 12월 (B)'})})",
                [doc_w, k1, e1.key],
            )
            page.wait_for_timeout(500)
            page.keyboard.press("Enter")
            page.wait_for_timeout(300)  # a person pauses after Enter
            page.keyboard.type("둘째 줄")
            page.wait_for_timeout(1000)
            page.keyboard.type(" 끝")
            waiting = page.locator("[data-toolbar-note]").inner_text()
            frame.locator("#s5 li").first.click()  # another text: the typing goes on there
            page.wait_for_timeout(600)
            page.keyboard.press("End")
            page.keyboard.type(" (계속)")
            frame.locator("#s5").click(position={"x": 6, "y": 6})  # the slide itself: the text closes
            got = wait_source(doc_w, lambda t: "(계속)" in t, "W1")
            check(
                "V2f-B1: typing goes on through Enter, a pause and another text while a version from elsewhere waits",
                "<p>질문은 #product-retro 채널로 하나</p>\n  <p>둘째 줄 끝</p>" in got
                and "추천 기능 정식 출시 (계속)" in got
                and "제품팀 · 2026년 12월 (B)" in got,
                got[got.find('<section class="slide" id="s6"') :][:300],
            )
            check("V2f-B1: meanwhile the toolbar says a new version is waiting", "새 판" in waiting, waiting)
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("p", has_text="(B)")).to_be_visible(timeout=5000)
            check(
                "V2f-B1: when the text closes, the waiting version is drawn",
                page.locator("[data-ver]").inner_text() == f"판 {server_label(doc_w)}",
            )
            # keys typed right after 삽입 → 새 문단, while the preview draws it
            page.wait_for_timeout(800)
            frame.locator("#s2 h2").click()
            page.click("[data-insert] summary")
            page.click('[data-ins="p"]')
            page.keyboard.type("바로 씀")  # no waiting at all
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("p.hpe-editing")).to_be_visible(timeout=10000)
            page.wait_for_timeout(300)
            page.click('[data-cmd="save"]')
            got = wait_source(doc_w, lambda t: "바로 씀" in t, "W2")
            check(
                "V2f-B1: keys typed right after 삽입 land in the new paragraph",
                "<h2>핵심 지표</h2>\n  <p>바로 씀</p>" in got,
                got[got.find("핵심 지표") :][:80],
            )
            # V2g N1: typed first, then 삽입 → 새 문단, then typing at once (and text arriving in one go, as from an IME)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1200)
            frame.locator("#s3 h2").click()
            page.keyboard.press("End")
            page.keyboard.type("!")
            page.click("[data-insert] summary")
            page.click('[data-ins="p"]')
            page.keyboard.type("곧바로", delay=25)
            page.keyboard.insert_text(" 한 번에")
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("p.hpe-editing")).to_be_visible(timeout=10000)
            page.wait_for_timeout(300)
            page.click('[data-cmd="save"]')
            got = wait_source(doc_w, lambda t: "곧바로" in t, "N1")
            check(
                "V2g-N1: typed, then 삽입 → 새 문단, then typing at once: every key lands in the new paragraph",
                "<h2>잘한 점!</h2>\n  <p>곧바로 한 번에</p>" in got,
                got[got.find("잘한 점") :][:60],
            )
            # V2g N2/N3: while a version from elsewhere waits, moving to the very text it changed draws it first
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1200)
            frame.locator("#s4 h2").click()
            page.keyboard.press("End")
            page.keyboard.type(" (A)")
            now = source(doc_w)
            kb, eb = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "li" and "결제 오류" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '결제 오류가 두 번 났다 (B 탭)'})})",
                [doc_w, kb, eb.key],
            )
            page.wait_for_timeout(600)
            note = page.locator("[data-toolbar-note]").inner_text()
            check(
                "V2g-N2: the waiting note does not send the person to Esc (which drops the typing)",
                "새 판" in note and "Esc" not in note,
                note,
            )
            frame.locator("li", has_text="결제 오류").click()  # the text the waiting version changed
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("li.hpe-editing", has_text="(B 탭)")).to_be_visible(timeout=10000)
            page.keyboard.press("End")
            page.keyboard.type(" + A")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_w, lambda t: "(B 탭) + A" in t, "N3")
            check(
                "V2g-N3: moving to a text the waiting version changed opens it as it is now; the typing on both texts is kept",
                "<h2>아쉬운 점 (A)</h2>" in got and "<li>결제 오류가 두 번 났다 (B 탭) + A</li>" in got,
                got[got.find("아쉬운 점") :][:160],
            )
            check(
                "V2g-N3: and nothing was refused",
                page.locator(".ev.error").count() == 0,
                page.locator(".ev.error").all_inner_texts().__repr__()[:200],
            )
            # an undo while a version from elsewhere waits shows that version first, it does not take it back unseen
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1200)
            frame.locator("#s6 h1").click()
            page.keyboard.press("End")
            page.keyboard.type("~")
            now = source(doc_w)
            kc, ec = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "li" and "웹 버전" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '웹 버전 리뉴얼 (C 탭)'})})",
                [doc_w, kc, ec.key],
            )
            page.wait_for_timeout(600)
            page.click("[data-undo]")
            page.wait_for_timeout(2500)
            got = source(doc_w)
            frame = page.locator("iframe[data-frame]").content_frame
            check(
                "V2g: 되돌리기 while a version from elsewhere waits shows it first instead of undoing it unseen",
                "(C 탭)" in got
                and "감사합니다~" in got
                and frame.locator("li", has_text="(C 탭)").count() == 1,
            )
            # after 삽입 the person goes to the chat box: what they type stays there
            frame.locator("#s2 h2").click()
            page.click("[data-insert] summary")
            page.click('[data-ins="p"]')
            page.click("#ask-text")
            page.keyboard.type("채팅에 쓰는 글")
            page.wait_for_timeout(2500)
            check(
                "V2g: after 삽입, typing that moved to the chat box stays in the chat box",
                page.locator("#ask-text").input_value() == "채팅에 쓰는 글",
                page.locator("#ask-text").input_value(),
            )
            page.fill("#ask-text", "")

            # V2h: the text clicked while a version waits is found in the new version by where it went (repeated footers,
            # shifted numbers), keys typed at once are kept (slow answers stood in by a delay), and a deleted one is said
            rep_src = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>반복</title></head><body>\n'
                '<section id="a"><h2>첫 장</h2><p>첫 본문</p><p class="foot">같은 꼬리말</p></section>\n'
                '<section id="b"><h2>둘째 장</h2><p>둘째 본문</p><p class="foot">같은 꼬리말</p></section>\n'
                '<section id="c"><h2>셋째 장</h2><p>지울 문단</p><p class="foot">같은 꼬리말</p></section>\n</body></html>\n'
            )
            rep_file = Path(data) / "repeat.html"
            rep_file.write_text(rep_src, encoding="utf-8")
            doc_r2, frame = upload(rep_file)

            def slow(route):
                time.sleep(0.4)
                route.continue_()

            page.route("**/locate*", slow)
            frame.locator("#a p", has_text="첫 본문").click()
            page.keyboard.press("End")
            page.keyboard.type(" 하나")
            now = source(doc_r2)
            ka, ea = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "h2" and "첫 장" in now[e.start : e.end]
            )
            page.evaluate(  # another tab puts a line in the first slide: every number after it moves
                "async ([doc, k, key]) => fetch(`/docs/${doc}/insert`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, what: 'hr'})})",
                [doc_r2, ka, ea.key],
            )
            page.wait_for_timeout(600)
            frame.locator("#b p.foot").click()  # a footer repeated on every slide: which one is not guessed
            page.wait_for_timeout(100)
            page.keyboard.type(" 둘")
            page.keyboard.insert_text(" 셋")
            expect(page.locator(".ev.error", has_text="다시 눌러 주세요")).to_be_visible(timeout=10000)
            told = page.locator(".ev.error").last.inner_text()
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("hr")).to_be_visible(timeout=10000)  # the waiting version is drawn
            page.wait_for_timeout(400)
            frame.locator("#b p.foot").click()  # clicked again in the new version
            page.wait_for_timeout(300)
            page.keyboard.press("End")
            page.keyboard.type(" 넷")
            page.wait_for_timeout(300)
            page.click('[data-cmd="save"]')
            got = wait_source(doc_r2, lambda t: "같은 꼬리말 넷" in t, "V2h-1")
            want = (
                rep_src.replace("<p>첫 본문</p>", "<p>첫 본문 하나</p>")
                .replace("<h2>첫 장</h2>", "<h2>첫 장</h2><hr>")
                .replace(
                    '<p>둘째 본문</p><p class="foot">같은 꼬리말</p>',
                    '<p>둘째 본문</p><p class="foot">같은 꼬리말 넷</p>',
                )
            )
            check(
                "V2k: a repeated footer clicked while a version waits is not guessed; the person is told, with what they typed",
                got == want and "둘 셋" in told,
                got[got.find("<section") :][:400] + " | " + told[:160],
            )
            # a text the waiting version removed: nothing else opens, the person is told, and what they typed goes into
            # the next text they open
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1200)
            frame.locator("#b h2").click()
            page.keyboard.press("End")
            page.keyboard.type("!")
            now = source(doc_r2)
            kd, ed = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "p" and "지울 문단" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/element`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, op: 'del'})})",
                [doc_r2, kd, ed.key],
            )
            page.wait_for_timeout(600)
            frame.locator("#c p", has_text="지울 문단").click()
            page.wait_for_timeout(100)
            page.keyboard.type(" 다섯")
            expect(page.locator(".ev.error", has_text="찾지 못했습니다").last).to_contain_text(
                "다섯", timeout=10000
            )
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("#c p", has_text="지울 문단")).to_have_count(0, timeout=10000)
            page.wait_for_timeout(500)
            got = source(doc_r2)
            gone_focus = page.evaluate("() => document.activeElement.hasAttribute('data-type-ahead')")
            check(
                "V2h/V2k: a text the waiting version removed opens nothing; the person is told with what they typed (put nowhere), and the page lets go of the keyboard",
                "다섯" not in got
                and "지울 문단" not in got
                and "<h2>둘째 장!</h2>" in got
                and not gone_focus,
                got[got.find('id="c"') :][:120],
            )
            page.unroute("**/locate*", slow)
            # Ctrl+Z inside a text right after Enter, while a version waits: the version is shown, not undone unseen
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1200)
            frame.locator("#a p", has_text="첫 본문").click()
            page.keyboard.press("End")
            page.keyboard.press("Enter")
            wait_source(doc_r2, lambda t: t.count("<p>") >= 7, "split")
            now = source(doc_r2)
            kh, eh = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "h2" and "셋째 장" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '셋째 장 (D 탭)'})})",
                [doc_r2, kh, eh.key],
            )
            page.wait_for_timeout(600)
            page.keyboard.press("Control+z")
            page.wait_for_timeout(2500)
            check(
                "V2h: Ctrl+Z in a text while a version waits shows that version instead of undoing it unseen",
                "(D 탭)" in source(doc_r2),
            )

            # V2i: a correction click while the first lookup is still on its way (slow answers): the last click wins
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(1500)
            frame.locator("#b h2").click()
            page.keyboard.press("End")
            page.keyboard.type("?")
            now = source(doc_r2)
            kx, ex = next(
                (k, e)
                for k, e in enumerate(hd.elements(now))
                if e.tag == "h2" and "첫 장" in now[e.start : e.end]
            )
            page.evaluate(
                "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '첫 장 (E 탭)'})})",
                [doc_r2, kx, ex.key],
            )
            page.wait_for_timeout(600)

            # (network latency set in the browser: a route handler that sleeps would hold the check itself up)
            cdp = page.context.new_cdp_session(page)
            cdp.send("Network.enable")
            cdp.send(
                "Network.emulateNetworkConditions",
                {
                    "offline": False,
                    "latency": 100,
                    "downloadThroughput": -1,
                    "uploadThroughput": -1,
                },  # (where the old code lost the words)
            )
            frame.locator("#a p", has_text="첫 본문").click()  # the wrong one…
            page.wait_for_timeout(
                150
            )  # (a correction while the first click's save and lookup are on their way)
            frame.locator("#b p", has_text="둘째 본문").click()  # …corrected
            page.wait_for_timeout(100)
            page.keyboard.type(" 정정")
            frame = page.locator("iframe[data-frame]").content_frame
            expect(frame.locator("#b p.hpe-editing", has_text="둘째 본문")).to_be_visible(timeout=10000)
            page.wait_for_timeout(300)
            page.click('[data-cmd="save"]')
            cdp.send(
                "Network.emulateNetworkConditions",
                {"offline": False, "latency": 0, "downloadThroughput": -1, "uploadThroughput": -1},
            )
            got = wait_source(doc_r2, lambda t: "정정" in t, "V2i")
            check(
                "V2i: a correction click while the first lookup is on its way: the words go to the text clicked last",
                "<p>둘째 본문 정정</p>" in got and "<p>첫 본문 하나</p>" in got and got.count("정정") == 1,
                got[got.find("<section") :][:300],
            )

            # V2l: the correction made as a person presses (the button down for 100 ms) while the waiting version is being
            # drawn: the press starts on the preview shown and may end after the new one has taken its place (pictures
            # loading, slow network). It is acted on where it started: the words go to the text pressed last
            ez_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>그림 덱</title></head><body>\n'
                '<section id="a"><h2>첫 장</h2><p>첫 본문</p><img src="img/a.png" width="40"></section>\n'
                '<section id="b"><h2>둘째 장</h2><p>둘째 본문</p><img src="img/b.png" width="40"></section>\n</body></html>\n'
            )
            ez_file = Path(data) / "early.zip"
            with zipfile.ZipFile(ez_file, "w") as z:
                z.writestr("deck/index.html", ez_html)
                z.writestr("deck/img/a.png", PNG_RED)
                z.writestr("deck/img/b.png", PNG_RED)

            def latency(ms):
                cdp.send(
                    "Network.emulateNetworkConditions",
                    {"offline": False, "latency": ms, "downloadThroughput": -1, "uploadThroughput": -1},
                )

            def text_of(doc):  # (a zip downloads as a zip: the HTML in it, as the HTML tab has it)
                return page.evaluate(
                    "async (doc) => (await (await fetch(`/docs/${doc}/source`)).json()).text", doc
                )

            for lat, after in ((100, 50), (300, 250)):
                doc_ez, frame = upload(ez_file)
                box_b = frame.locator("#b h2").bounding_box()
                frame.locator("#b p").click()
                page.keyboard.press("End")
                page.keyboard.type("?")
                now = text_of(doc_ez)
                ke, ee = next(
                    (k, e)
                    for k, e in enumerate(hd.elements(now))
                    if e.tag == "h2" and "첫 장" in now[e.start : e.end]
                )
                page.evaluate(
                    "async ([doc, k, key]) => fetch(`/docs/${doc}/block`, {method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({k, key, new: '첫 장 (F 탭)'})})",
                    [doc_ez, ke, ee.key],
                )
                page.wait_for_timeout(600)
                latency(lat)
                box_a = frame.locator("#a p").bounding_box()
                # the wrong one (a plain mouse click: a locator's click would wait for the preview it starts loading)
                page.mouse.click(box_a["x"] + 20, box_a["y"] + box_a["height"] / 2)
                page.wait_for_function("() => !!document.querySelector('iframe[data-frame-next]')", polling=5, timeout=15000)
                page.wait_for_timeout(after)  # the new version is loading behind the preview shown
                page.mouse.move(box_b["x"] + 30, box_b["y"] + box_b["height"] / 2)
                page.mouse.down()  # no waiting for anything: a person's press
                page.wait_for_timeout(100)
                page.mouse.up()
                page.wait_for_timeout(400)
                page.keyboard.type(" 추가")
                page.wait_for_timeout(1500 + 8 * lat)
                latency(0)
                page.click('[data-cmd="save"]')
                end = time.time() + 15
                got = text_of(doc_ez)
                while "추가" not in got and time.time() < end:
                    page.wait_for_timeout(250)
                    got = text_of(doc_ez)
                check(
                    f"V2l: a correction pressed for 100 ms while the waiting version is drawn ({lat} ms network): the words go to it",
                    # (at the place pressed, in the title of the second slide; nothing in the first)
                    re.search(r'<section id="b"><h2>[^<]*추가[^<]*</h2>', got) is not None
                    and "추가" not in got[got.find('id="a"') : got.find('id="b"')],
                    got[got.find("<section") :][:240],
                )

            # V2l: a version from elsewhere that arrives while this page's own save is on its way (another tab copies the
            # first slide right after 저장, moving every number after it): the element picked stays the one picked
            race_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>경주</title></head><body>\n'
                + "".join(
                    f'<section id="r{i}"><h2>{n} 장</h2><p>{n} 본문</p></section>\n'
                    for i, n in enumerate(("첫째", "둘째", "셋째", "넷째"), 1)
                )
                + "</body></html>\n"
            )
            race_file = Path(data) / "race.html"
            race_file.write_text(race_html, encoding="utf-8")
            doc_rc, frame = upload(race_file)
            frame.locator("#r4 h2").click()
            page.keyboard.press("End")
            page.keyboard.type(" 둘")
            page.wait_for_timeout(300)
            now = source(doc_rc)
            k1, e1 = next(
                (k, e) for k, e in enumerate(hd.elements(now)) if e.tag == "section" and 'id="r1"' in now[e.start : e.end]
            )
            latency(100)
            page.click('[data-cmd="save"]')
            page.wait_for_timeout(30)
            other = urllib.request.Request(  # another tab (its own connection, not slowed)
                f"{base}/docs/{doc_rc}/element",
                data=json.dumps({"k": k1, "key": e1.key, "op": "dup"}).encode(),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": base},
            )
            urllib.request.urlopen(other, timeout=10).read()
            page.wait_for_timeout(3000)
            latency(0)
            frame = page.locator("iframe[data-frame]").content_frame
            got = source(doc_rc)
            panel = page.locator("[data-picked-text]").inner_text() if page.locator("[data-picked]").is_visible() else ""
            outlined = frame.locator(".hpe-sel").all_inner_texts()
            check(
                "V2l: a version from elsewhere during this page's save: after the redraw the picked element is still the one picked",
                got.count('id="r1"') == 2 and "넷째 장 둘" in panel and outlined == ["넷째 장 둘"],
                f"{panel!r} {outlined}",
            )

            # V2l: a document whose picture takes long: the preview is shown when ready (2.5 s at most), never before —
            # a click made where the text will be, then the chat box: every word stays in the chat box
            import http.server
            import threading

            class SlowPicture(http.server.BaseHTTPRequestHandler):
                def do_GET(self):  # noqa: N802
                    m = re.search(r"[?&]d=([0-9.]+)", self.path)
                    time.sleep(float(m.group(1)) if m else 6)  # (?d=S: answered after S seconds)
                    try:
                        self.send_response(200)
                        self.send_header("Content-Type", "image/png")
                        self.send_header("Content-Length", str(len(PNG_RED)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(PNG_RED)
                    except OSError:
                        pass

                def log_message(self, *a):
                    pass

            slow = http.server.ThreadingHTTPServer(("127.0.0.1", 0), SlowPicture)
            threading.Thread(target=slow.serve_forever, daemon=True).start()
            slow_file = Path(data) / "slow.html"
            slow_file.write_text(
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>느린 그림</title></head><body>\n'
                f'<section><h2>첫째 장</h2><img src="http://127.0.0.1:{slow.server_port}/p.png" width="80" height="30"></section>\n'
                '<section><h2>둘째 장</h2><p id="typing">여기에 쓴다</p></section>\n</body></html>\n',
                encoding="utf-8",
            )
            page.goto(base + "/")
            page.set_input_files("input[type=file]", str(slow_file))
            page.wait_for_url("**/docs/*", wait_until="commit")
            doc_sl = page.url.rsplit("/", 1)[1]
            t_open = time.time()
            frame = page.locator("iframe[data-frame]").content_frame
            frame.locator("#typing").wait_for(state="attached", timeout=15000)
            hidden_first = page.locator("iframe[data-frame]").get_attribute("inert") is not None
            tb = frame.locator("#typing").bounding_box()
            page.mouse.click(tb["x"] + 40, tb["y"] + tb["height"] / 2)  # where the text will be
            page.wait_for_timeout(300)
            page.locator("#ask-text").click()
            question = "둘째 장 제목을 바꿔 줘"
            for ch in question:
                page.keyboard.insert_text(ch)
                page.wait_for_timeout(250)
            expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
            t_ready = time.time() - t_open
            page.wait_for_timeout(800)
            got = source(doc_sl)
            check(
                "V2l: a slow picture: the preview shows once ready (not before, at most ~2.5 s), a click before then opens nothing and the chat box keeps every word",
                hidden_first
                and t_ready < 5
                and page.locator("#ask-text").input_value() == question
                and frame.locator(".hpe-editing").count() == 0
                and got == slow_file.read_text(encoding="utf-8"),
                f"inert at first={hidden_first} ready after {t_ready:.1f}s chat={page.locator('#ask-text').input_value()!r}",
            )
            page.locator("#ask-text").fill("")
            frame.locator("#typing").click()
            page.keyboard.press("End")
            page.keyboard.type("!")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_sl, lambda t: "쓴다!" in t, "V2l-B2")
            check("V2l: and once shown, before the picture has come, it is edited as usual", "<p id=\"typing\">여기에 쓴다!</p>" in got)

            # V2m: the person has a text open; another tab's version loads behind (a slow picture) and meanwhile they
            # press a picture to pick it: after the swap the picture is picked (not the text again), and 삭제 removes it
            def other_tab(doc, path, body):
                req = urllib.request.Request(
                    f"{base}/docs/{doc}/{path}",
                    data=json.dumps(body).encode(),
                    method="POST",
                    headers={"Content-Type": "application/json", "Origin": base},
                )
                return json.loads(urllib.request.urlopen(req, timeout=10).read())

            def press(box, hold_ms=90):
                page.mouse.move(box["x"] + min(30, box["width"] / 2), box["y"] + box["height"] / 2)
                page.mouse.down()
                page.wait_for_timeout(hold_ms)
                page.mouse.up()

            def wait_next(timeout=10000):  # the next version's preview appears behind (polled in the page: it may be brief)
                page.wait_for_function(
                    "() => !!document.querySelector('iframe[data-frame-next]')", polling=5, timeout=timeout
                )

            def wait_swap(timeout=15000):
                page.wait_for_function(
                    "() => !document.querySelector('iframe[data-frame-next]')", polling=5, timeout=timeout
                )

            pc_file = Path(data) / "pick-carry.html"
            pc_file.write_text(
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>고르기</title></head><body>\n'
                f'<section id="pa"><h2>첫째 장</h2><img src="http://127.0.0.1:{slow.server_port}/p.png?d=1.5" width="60" height="20" alt="느린"></section>\n'
                '<section id="pb"><h2>둘째 장</h2><p id="pt">열어 둘 글</p>'
                f'<img id="pic" src="data:image/png;base64,{base64.b64encode(PNG_RED).decode()}" width="60" height="40" alt="점"></section>\n</body></html>\n',
                encoding="utf-8",
            )
            doc_pc, frame = upload(pc_file)
            page.wait_for_timeout(1500)
            frame.locator("#pt").click()  # open, nothing typed
            page.wait_for_timeout(300)
            now = source(doc_pc)
            kh, eh = next((k, e) for k, e in enumerate(hd.elements(now)) if e.tag == "h2" and "첫째 장" in now[e.start : e.end])
            other_tab(doc_pc, "block", {"k": kh, "key": eh.key, "new": "첫째 장 (H 탭)"})
            wait_next()
            press(frame.locator("#pic").bounding_box())
            wait_swap()
            page.wait_for_timeout(800)
            frame = page.locator("iframe[data-frame]").content_frame
            tag_now = page.locator("[data-picked-tag]").inner_text()
            open_now = frame.locator(".hpe-editing").count()
            page.click('[data-op="del"]')
            got = wait_source(doc_pc, lambda t: 'id="pic"' not in t, "V2m-N1")
            check(
                "V2m: a picture pressed while a version loads behind an open text is the one picked; 삭제 removes it, not the text",
                tag_now == "<img>" and open_now == 0 and 'id="pic"' not in got and "열어 둘 글" in got and "(H 탭)" in got,
                f"{tag_now} open={open_now} pic_left={'id=\"pic\"' in got}",
            )

            # V2m: a correction pressed (100 ms) just before the new preview takes the old one's place — the moment is
            # measured first (a slow picture makes it steady); the words go to the text pressed last
            sw_file = Path(data) / "swap.html"
            sw_file.write_text(
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>바꿈</title></head><body>\n'
                f'<section id="s1"><h2>첫째 장</h2><img src="http://127.0.0.1:{slow.server_port}/p.png?d=0.8" width="60" height="20" alt="느린"></section>\n'
                '<section id="s2"><h2>둘째 장</h2><p>둘째 본문</p></section>\n'
                '<section id="s3"><h2>셋째 장</h2><p>셋째 본문</p></section>\n'
                '<section id="s4"><h2>넷째 장</h2><p id="sw">여기에 쓴다</p></section>\n</body></html>\n',
                encoding="utf-8",
            )
            sw_ok = []
            for _ in range(3):
                doc_sw, frame = upload(sw_file)
                page.wait_for_timeout(1200)
                now = source(doc_sw)
                k1, e1 = next((k, e) for k, e in enumerate(hd.elements(now)) if e.tag == "h2" and "첫째 장" in now[e.start : e.end])
                # calibration: another tab's version with nothing open: how long from the next preview appearing to the swap
                page.evaluate("() => { window.__swapT = null; }")
                other_tab(doc_sw, "block", {"k": k1, "key": e1.key, "new": "첫째 장 (I)"})
                wait_next()
                t0 = page.evaluate("() => performance.now()")
                wait_swap()
                took = page.evaluate("() => performance.now()") - t0
                page.wait_for_timeout(800)
                frame = page.locator("iframe[data-frame]").content_frame
                h2b, p3b = frame.locator("#s2 h2").bounding_box(), frame.locator("#s3 p").bounding_box()
                frame.locator("#sw").click()
                page.keyboard.press("End")
                page.keyboard.type(" 하나")
                now = source(doc_sw)
                k1, e1 = next((k, e) for k, e in enumerate(hd.elements(now)) if e.tag == "h2" and "첫째 장" in now[e.start : e.end])
                other_tab(doc_sw, "block", {"k": k1, "key": e1.key, "new": "첫째 장 (J)"})
                page.wait_for_timeout(500)
                press(p3b, 60)  # the wrong one (a version waits: it is drawn, and this text looked for in it)
                wait_next()
                t1 = page.evaluate("() => performance.now()")
                page.wait_for_timeout(max(0, int(took) - 30 - int(page.evaluate("() => performance.now()") - t1)))
                press(h2b, 100)  # corrected, ~30 ms before the swap
                page.wait_for_timeout(400)
                page.keyboard.type(" 추가")
                page.wait_for_timeout(1200)
                page.click('[data-cmd="save"]')
                got = wait_source(doc_sw, lambda t: "추가" in t, "V2m-B1")
                sw_ok.append(
                    re.search(r'<section id="s2"><h2>[^<]*추가[^<]*</h2>', got) is not None
                    and "추가" not in got[got.find('id="s3"') : got.find('id="s4"')]
                )
            check(
                "V2m: a correction pressed for 100 ms about 30 ms before the swap: the words go to the text pressed last (3 runs)",
                all(sw_ok),
                str(sw_ok),
            )

            # V2m: a document with its own Content-Security-Policy meta (no inline scripts): shown and editable as any
            csp_src = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8">'
                "<meta http-equiv=\"Content-Security-Policy\" content=\"default-src 'self' data:; script-src 'self'\">"
                "<title>CSP</title></head><body>\n<h1>제목</h1>\n<p id=\"cp\">본문</p>\n</body></html>\n"
            )
            csp_file = Path(data) / "csp.html"
            csp_file.write_text(csp_src, encoding="utf-8")
            doc_cs, frame = upload(csp_file)
            frame.locator("#cp").click()
            page.keyboard.press("End")
            page.keyboard.type(" 고침")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_cs, lambda t: "고침" in t, "V2m-N2")
            check(
                "V2m: a document with its own CSP meta is shown and edited by hand; its meta is kept in the file",
                got == csp_src.replace("<p id=\"cp\">본문</p>", "<p id=\"cp\">본문 고침</p>"),
                got[-160:],
            )
            slow.shutdown()

            # V2l: a text opened by a click (nothing typed yet) when another tab's version arrives: it opens again in the new
            # version with the caret where it was, and the words typed meanwhile go there
            carry_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>이어 쓰기</title></head><body>\n'
                '<section id="ca"><h2>첫 장</h2><p>첫 본문입니다</p></section>\n'
                '<section id="cb"><h2>둘째 장</h2><p>둘째 본문입니다 여기까지</p></section>\n</body></html>\n'
            )
            carry_file = Path(data) / "carry.html"
            carry_file.write_text(carry_html, encoding="utf-8")
            doc_cy, frame = upload(carry_file)
            pb = frame.locator("#cb p").bounding_box()
            page.mouse.click(pb["x"] + 40, pb["y"] + pb["height"] / 2)  # inside the words
            page.wait_for_timeout(400)
            now = source(doc_cy)
            kc, ec = next(
                (k, e) for k, e in enumerate(hd.elements(now)) if e.tag == "h2" and "첫 장" in now[e.start : e.end]
            )
            other = urllib.request.Request(
                f"{base}/docs/{doc_cy}/block",
                data=json.dumps({"k": kc, "key": ec.key, "new": "첫 장 (G 탭)"}).encode(),
                method="POST",
                headers={"Content-Type": "application/json", "Origin": base},
            )
            urllib.request.urlopen(other, timeout=10).read()
            for ch in " 추가":
                page.keyboard.insert_text(ch)
                page.wait_for_timeout(110)
            page.wait_for_timeout(800)
            page.click('[data-cmd="save"]')
            got = wait_source(doc_cy, lambda t: "추가" in t, "V2l-carry")
            line_b = next((ln for ln in got.splitlines() if 'id="cb"' in ln), "")
            check(
                "V2l: a text only opened when another tab's version arrives opens again there, caret in place: the words go where it was",
                "첫 장 (G 탭)" in got
                and "추가" in line_b
                and "<p>둘째 본문입니다 여기까지 추가</p>" not in line_b
                and "<p> 추가" not in line_b
                and frame.locator("#ca h2").inner_text() == "첫 장 (G 탭)",
                line_b,
            )

            # a presenting deck: every slide pointer-events:none (a click anywhere turns the slide), keys turn slides,
            # user-select:none, a decoration with a watermark over everything. In 편집 a click opens the text under the
            # pointer, typing (space, Backspace) goes into it, and arrow keys still turn slides while no text is open
            pres_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>발표 덱</title><style>\n'
                "html,body{margin:0;height:100%;overflow:hidden;user-select:none;background:#07121e;color:#eef0f3;font:24px sans-serif}\n"
                ".slide{position:absolute;inset:0;padding:60px;opacity:0;visibility:hidden;pointer-events:none}\n"
                ".slide.on{opacity:1;visibility:visible}\n"
                ".veil{position:absolute;inset:0;pointer-events:none}.wm{position:absolute;right:20px;bottom:10px;margin:0}\n"
                "</style></head><body>\n"
                '<section class="slide on"><h1 id="d1">첫 장 제목</h1><p id="d1p">첫 장 본문</p></section>\n'
                '<section class="slide"><h1 id="d2">둘째 장 제목</h1></section>\n'
                '<div class="veil"><p class="wm">대외비</p></div>\n'
                "<script>\nconst SL=[...document.querySelectorAll('.slide')];let i=0;\n"
                "function go(n){i=Math.max(0,Math.min(SL.length-1,n));SL.forEach((s,k)=>s.classList.toggle('on',k===i))}\n"
                "addEventListener('keydown',e=>{if([' ','ArrowRight','ArrowDown','Enter'].includes(e.key)){e.preventDefault();go(i+1)}"
                "else if(['ArrowLeft','ArrowUp','Backspace'].includes(e.key)){e.preventDefault();go(i-1)}});\n"
                "addEventListener('click',()=>go(i+1));\n</script>\n</body></html>\n"
            )
            pres_file = Path(data) / "presenting.html"
            pres_file.write_text(pres_html, encoding="utf-8")
            doc_pr, frame = upload(pres_file)
            point = """(id) => { const r = document.getElementById(id).getBoundingClientRect();
                const e = document.elementFromPoint(r.left + 30, r.top + r.height / 2);
                return e.id || e.tagName; }"""
            hit_edit = view().evaluate(point, "d1")  # 편집: the page's pointer-events:none is off for the texts
            cursor_edit = view().evaluate("() => getComputedStyle(document.getElementById('d1')).cursor")
            page.click('[data-tab="view"]')
            page.wait_for_timeout(300)
            hit_view = view().evaluate(point, "d1")  # 미리보기: the page as it is
            page.click('[data-tab="edit"]')
            page.wait_for_timeout(300)

            def pres_state():
                return view().evaluate(
                    """() => ({ slide: [...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')),
                    open: (document.querySelector('.hpe-editing') || {}).id || null })"""
                )

            hb = frame.locator("#d1").bounding_box()
            page.mouse.click(hb["x"] + 30, hb["y"] + hb["height"] / 2)  # on the letters of the first title
            page.wait_for_timeout(400)
            opened = pres_state()
            page.keyboard.press("End")
            page.keyboard.type(" 고침 a")
            page.keyboard.press("Backspace")
            page.keyboard.type("b")
            pb = frame.locator("#d1p").bounding_box()
            page.mouse.click(pb["x"] + 20, pb["y"] + pb["height"] / 2)  # the body text: the title is saved
            page.wait_for_timeout(400)
            second = pres_state()
            page.keyboard.press("Escape")  # the text closes; the paragraph stays picked
            got = wait_source(doc_pr, lambda t: "고침 b" in t, "pres")
            page.keyboard.press("Escape")  # nothing picked
            page.wait_for_timeout(200)
            page.keyboard.press("ArrowRight")  # nothing picked: the deck's own keys turn the slide
            page.wait_for_timeout(300)
            turned = pres_state()
            tb = frame.locator("#d2").bounding_box()
            page.mouse.click(tb["x"] + 30, tb["y"] + tb["height"] / 2)
            page.wait_for_timeout(400)
            third = pres_state()
            page.keyboard.press("Escape")
            check(
                "presenting deck (slides pointer-events:none, click = next): a click opens the text under it, space and "
                "Backspace type, arrow keys turn slides while no text is open",
                opened == {"slide": 0, "open": "d1"}
                and second == {"slide": 0, "open": "d1p"}
                and '<h1 id="d1">첫 장 제목 고침 b</h1>' in got
                and got == pres_html.replace("첫 장 제목</h1>", "첫 장 제목 고침 b</h1>")
                and turned["slide"] == 1
                and third == {"slide": 1, "open": "d2"}
                and hit_edit == "d1"
                and cursor_edit == "text"
                and hit_view == "BODY",
                f"{opened} {second} {turned} {third} hit edit={hit_edit} cursor={cursor_edit} view={hit_view}",
            )
            page.screenshot(path=str(out / "PR-presenting.png"))

            # the second title is still picked (its text closed with Esc): Backspace, Enter and Space are the deck's
            # keys too (back, on, on) and must not turn it while something is picked; with nothing picked they do
            def pres_pick():
                return view().evaluate(
                    """() => ({ slide: [...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')),
                    picked: (document.querySelector('.hpe-sel') || {}).id || null })"""
                )

            held = [pres_pick()]
            for key in ("Backspace", "Enter", "Space", "Shift+Space"):
                page.keyboard.press(key)
                page.wait_for_timeout(250)
                held.append(pres_pick())
            page.keyboard.press("Escape")  # nothing picked
            page.wait_for_timeout(200)
            page.keyboard.press("Backspace")
            page.wait_for_timeout(300)
            freed = pres_pick()
            check(
                "편집: with an element picked, Backspace, Enter and Space do not reach a deck that turns on them; "
                "with nothing picked they do",
                all(h == {"slide": 1, "picked": "d2"} for h in held)
                and freed == {"slide": 0, "picked": None}
                and source(doc_pr) == got,
                f"{held} then {freed}",
            )

            # a deck whose slides not shown are only faded out (opacity 0, no visibility:hidden) and lie over the one
            # shown: a click opens the text that can be seen, with the caret where it was clicked
            fade_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>흐린 장</title><style>\n'
                "body{margin:0;height:100vh;font:28px sans-serif}\n"
                ".s{position:absolute;inset:0;padding:60px;opacity:0;pointer-events:none;background:#fff}\n"
                ".s.on{opacity:1}\n"
                "</style></head><body>\n"
                '<section class="s on"><h1 id="f1">보이는 제목입니다</h1></section>\n'
                '<section class="s"><h1 id="f2">가려진 제목입니다</h1></section>\n'
                "</body></html>\n"
            )
            fade_file = Path(data) / "faded.html"
            fade_file.write_text(fade_html, encoding="utf-8")
            doc_fd, frame = upload(fade_file)
            fb1 = frame.locator("#f1").bounding_box()
            page.mouse.click(fb1["x"] + 4, fb1["y"] + fb1["height"] / 2)  # before the first letter
            page.wait_for_timeout(400)
            fade_open = view().evaluate("() => (document.querySelector('.hpe-editing') || {}).id || null")
            page.keyboard.type("X")
            page.keyboard.press("Escape")  # (discards: nothing is saved)
            page.wait_for_timeout(300)
            page.mouse.click(fb1["x"] + 4, fb1["y"] + fb1["height"] / 2)
            page.wait_for_timeout(400)
            page.keyboard.type("앞")
            page.click('[data-cmd="save"]')
            got = wait_source(doc_fd, lambda t: "앞" in t, "faded")
            check(
                "faded deck (slides not shown are opacity 0 over the one shown): a click opens the text that can be seen, "
                "the caret where it was clicked",
                fade_open == "f1" and '<h1 id="f1">앞보이는 제목입니다</h1>' in got and "가려진 제목입니다</h1>" in got,
                f"open={fade_open} {next((ln for ln in got.splitlines() if 'f1' in ln), '')}",
            )

            # PowerPoint-like: a deck zoomed to half its size that shows one slide at a time (its parts one press at a
            # time). 이전 장 / 다음 장 turn it; the picked element moves by its frame's edge, sizes by a handle, and
            # nudges with the arrow keys (one version for a run); after each redraw, and after an undo, the same slide
            # with the same parts is shown
            def png_of(w, h, rgb):  # (a picture that draws: the deck is looked at in the screenshot)
                rows = b"".join(b"\x00" + bytes(rgb) * w for _ in range(h))

                def chunk(kind, body):
                    return struct.pack(">I", len(body)) + kind + body + struct.pack(">I", zlib.crc32(kind + body))

                head = struct.pack(">IIBBBBB", w, h, 8, 2, 0, 0, 0)
                return b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", head) + chunk(b"IDAT", zlib.compress(rows)) + chunk(b"IEND", b"")

            red_uri = "data:image/png;base64," + base64.b64encode(png_of(20, 10, (220, 40, 40))).decode()
            zoom_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>줄인 덱</title><style>\n'
                "html,body{margin:0;height:100%;overflow:hidden;background:#fff;font:24px sans-serif}\n"
                ".stage{position:absolute;left:0;top:0;width:1600px;height:900px;transform-origin:0 0;transform:scale(.5)}\n"
                ".slide{position:absolute;inset:0;padding:80px;opacity:0;visibility:hidden;pointer-events:none;transition:opacity .4s}\n"
                ".slide.on{opacity:1;visibility:visible}.f{opacity:0;transition:opacity .3s}.f.shown{opacity:1}\n"
                "</style></head><body><div class=\"stage\">\n"
                '<section class="slide on"><h1 id="z1">첫 장</h1></section>\n'
                '<section class="slide"><h1 id="z2">둘째 장</h1><p class="f" id="zf1">하나</p><p class="f" id="zf2">둘</p></section>\n'
                f'<section class="slide"><h1 id="z3">셋째 장</h1><img id="zim" src="{red_uri}" width="200" height="100" alt="빨강"></section>\n'
                "</div><script>\n"
                "const SL=[...document.querySelectorAll('.slide')];let i=0,st=0;const fr=SL.map(s=>[...s.querySelectorAll('.f')]);\n"
                "function paint(){SL.forEach((s,k)=>s.classList.toggle('on',k===i));fr[i].forEach((f,k)=>f.classList.toggle('shown',k<st))}\n"
                "function next(){if(st<fr[i].length)st++;else if(i<SL.length-1){i++;st=0}paint()}\n"
                "function prev(){if(st>0)st--;else if(i>0){i--;st=fr[i].length}paint()}\n"
                "addEventListener('keydown',e=>{if(e.key==='ArrowRight'||e.key===' '){e.preventDefault();next()}"
                "else if(e.key==='ArrowLeft'){e.preventDefault();prev()}});\n"
                "addEventListener('click',()=>next());\n</script></body></html>\n"
            )
            zoom_file = Path(data) / "zoomed.html"
            zoom_file.write_text(zoom_html, encoding="utf-8")
            doc_z, frame = upload(zoom_file)

            def zst():
                return view().evaluate(
                    """() => ({ slide: [...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')) + 1,
                    shown: [...document.querySelectorAll('.f.shown')].map(e => e.id).join(',') })"""
                )

            def drawn_v():
                return int(page.locator("iframe[data-frame]").get_attribute("data-ready") or -1)

            def wait_new(before):
                # the server's version changes from `before`, and that version is the one drawn
                end = time.time() + 15
                while time.time() < end:
                    v = server_label(doc_z)
                    if v != before and drawn_v() == v:
                        break
                    page.wait_for_timeout(200)
                page.wait_for_timeout(300)
                return server_label(doc_z)

            def part(name):
                fb = page.locator("iframe[data-frame]").bounding_box()
                r = view().evaluate(
                    "(n) => { const p = document.querySelector('hpe-part[data-part=' + n + ']'); if (!p || getComputedStyle(p).display === 'none') return null;"
                    " const r = p.getBoundingClientRect(); return { x: r.x + r.width / 4, y: r.y + r.height / 4 }; }",  # (off the handles)
                    name,
                )
                return (fb["x"] + r["x"], fb["y"] + r["y"]) if r else None

            def drag(at, dx, dy):
                page.mouse.move(at[0], at[1])
                page.mouse.down()
                for i in range(1, 11):
                    page.mouse.move(at[0] + dx * i / 10, at[1] + dy * i / 10)
                page.mouse.up()

            def tag_of(doc, id_):
                return re.search(rf'<[a-z0-9]+ id="{id_}"[^>]*>', source(doc)).group(0)

            z_start = (zst(), page.inner_text("[data-slide-at]"))
            page.click('[data-slide="1"]')
            page.wait_for_timeout(400)
            z_next = (zst(), page.inner_text("[data-slide-at]"))
            zb = frame.locator("#z2").bounding_box()
            page.mouse.click(zb["x"] + 10, zb["y"] + zb["height"] / 2)  # the title: opened and picked
            page.wait_for_timeout(300)
            page.keyboard.press("Escape")  # closed, still picked
            page.keyboard.press("Escape")  # nothing picked: → shows the slide's first part
            page.keyboard.press("ArrowRight")
            page.wait_for_timeout(400)
            z_part = zst()
            page.mouse.click(zb["x"] + 10, zb["y"] + zb["height"] / 2)
            page.wait_for_timeout(300)
            # ... and a click in the text now open (to move the caret), or a double click there (a word), is the
            # editor's as well: this deck turns on any click, and must not hear them
            page.mouse.click(zb["x"] + 40, zb["y"] + zb["height"] / 2)
            page.wait_for_timeout(250)
            page.mouse.dblclick(zb["x"] + 25, zb["y"] + zb["height"] / 2)
            page.wait_for_timeout(250)
            z_caret = (zst(), view().evaluate("() => !!document.querySelector('.hpe-editing')"))
            page.keyboard.press("Escape")
            v0 = server_label(doc_z)
            drag(part("left"), 50, 25)  # 50, 25 screen pixels = 100, 50 of the deck (zoomed to half)
            v_moved = wait_new(v0)
            z_moved = (tag_of(doc_z, "z2"), zst(), page.inner_text("[data-slide-at]"))
            page.click("[data-undo]")
            wait_new(v_moved)
            z_undo = (tag_of(doc_z, "z2"), zst())
            page.click('[data-slide="1"]')
            page.wait_for_timeout(500)
            ib = frame.locator("#zim").bounding_box()
            page.mouse.click(ib["x"] + 20, ib["y"] + 20)  # the picture: picked
            page.wait_for_timeout(300)
            v1 = server_label(doc_z)
            se = part("se")
            drag((se[0] - 1, se[1]), 30, 12)  # its corner: the shape is kept
            v_sized = wait_new(v1)
            z_sized = (tag_of(doc_z, "zim"), zst())
            for _ in range(3):
                page.keyboard.press("ArrowRight")
            page.keyboard.press("Shift+ArrowDown")
            wait_new(v_sized)
            z_nudged = (tag_of(doc_z, "zim"), zst(), server_label(doc_z))
            check(
                "PowerPoint-like: 이전/다음 장 turn a one-slide-at-a-time deck; a picked element moves by its edge and "
                "sizes by a handle (a zoomed deck's scale taken in), arrow keys nudge it (one version); the slide and "
                "its shown parts stay after each redraw and an undo",
                z_start == ({"slide": 1, "shown": ""}, "1 / 3")
                and z_next == ({"slide": 2, "shown": ""}, "2 / 3")
                and z_part == {"slide": 2, "shown": "zf1"}
                and z_moved == ('<h1 id="z2" style="translate: 100px 50px">', {"slide": 2, "shown": "zf1"}, "2 / 3")
                and z_undo == ('<h1 id="z2">', {"slide": 2, "shown": "zf1"})
                and z_sized[0] == f'<img id="zim" src="{red_uri}" width="200" height="100" alt="빨강" style="width: 260px; height: 130px">'
                and z_sized[1]["slide"] == 3
                and z_nudged[0].endswith('style="width: 260px; height: 130px; translate: 3px 10px">')
                and z_nudged[1]["slide"] == 3
                and z_nudged[2] == v_sized + 1,
                f"{z_start} {z_next} {z_part} {z_moved} {z_undo} {z_sized[0][-60:]} {z_sized[1]} {z_nudged[0][-70:]} {z_nudged[1:]}",
            )
            check(
                "편집: a click or a double click in a text that is already open moves the caret there and is not heard "
                "by the deck (one that turns on any click stays on its slide and its shown part)",
                z_caret == ({"slide": 2, "shown": "zf1"}, True),
                f"{z_caret}",
            )
            page.screenshot(path=str(out / "PP-moved-sized.png"))

            # the arrows over the preview turn the deck; a click on the slide itself does not, in 편집 nor in 미리보기
            page.keyboard.press("Escape")  # (nothing picked)

            def bare_click():
                fb = page.locator("iframe[data-frame]").bounding_box()
                page.mouse.click(fb["x"] + fb["width"] * 0.6, fb["y"] + fb["height"] * 0.85)
                page.wait_for_timeout(400)
                return zst()["slide"]

            def arrow(d):
                page.click(f'[data-turn="{d}"]')
                page.wait_for_timeout(500)
                return zst()["slide"]

            a_seen = page.is_visible('[data-turn="-1"]') and page.is_visible('[data-turn="1"]')
            s0 = zst()["slide"]
            a_prev = arrow(-1)
            a_bare_edit = bare_click()
            page.click('[data-tab="view"]')
            page.wait_for_timeout(400)
            a_bare_view = bare_click()
            a_next = arrow(1)
            a_end_off = page.locator('[data-turn="1"]').is_disabled() if a_next == 3 else None
            page.click('[data-tab="edit"]')
            page.wait_for_timeout(300)
            check(
                "arrows over the preview turn a deck one slide at a time (off at the end); a click on the slide does "
                "not turn it, in 편집 nor in 미리보기",
                a_seen and s0 == 3 and a_prev == 2 and a_bare_edit == 2 and a_bare_view == 2 and a_next == 3 and a_end_off,
                f"seen={a_seen} start={s0} prev={a_prev} bare(edit)={a_bare_edit} bare(view)={a_bare_view} next={a_next} end-off={a_end_off}",
            )
            page.screenshot(path=str(out / "PP-arrows.png"))

            # a deck turned by keys whose steps on hide parts of the slide (a zoom into one of them): one slide per
            # arrow, both ways, in the same preview (no redraw)
            steps_html = (
                '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>확대 단계</title><style>\n'
                "html,body{margin:0;height:100%;font:24px sans-serif}.slide{position:absolute;inset:0;padding:60px;display:none}"
                ".slide.on{display:block}.zoomA>:not(.a){display:none}.zoomB>:not(.b){display:none}\n"
                "</style></head><body>\n"
                '<section class="slide on"><h1>첫 장</h1><p class="a">가 부분</p><p class="b">나 부분</p></section>\n'
                '<section class="slide"><h1>둘째 장</h1></section>\n<section class="slide"><h1>셋째 장</h1></section>\n'
                "<script>\nconst SL=[...document.querySelectorAll('.slide')];const N=[2,0,0];let i=0,st=0;\n"
                "function paint(){SL.forEach((s,k)=>{s.classList.toggle('on',k===i);s.classList.toggle('zoomA',k===i&&st===1);"
                "s.classList.toggle('zoomB',k===i&&st===2)})}\n"
                "addEventListener('keydown',e=>{if(e.key==='ArrowRight'){e.preventDefault();if(st<N[i])st++;else if(i<SL.length-1){i++;st=0}paint()}"
                "else if(e.key==='ArrowLeft'){e.preventDefault();if(st>0)st--;else if(i>0){i--;st=N[i]}paint()}});\n"
                "</script></body></html>\n"
            )
            steps_file = Path(data) / "zoom-steps.html"
            steps_file.write_text(steps_html, encoding="utf-8")
            doc_st, frame = upload(steps_file)
            page.evaluate("() => { window.__shown = document.querySelector('iframe[data-frame]'); }")

            def st_now():
                return view().evaluate("[...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')) + 1")

            page.click('[data-turn="1"]')
            page.wait_for_timeout(600)
            st_next = st_now()
            page.click('[data-turn="-1"]')
            page.wait_for_timeout(600)
            st_back = st_now()
            st_same = page.evaluate("() => window.__shown === document.querySelector('iframe[data-frame]')")
            check(
                "a key deck whose steps on hide parts (zoom steps): › and ‹ turn one slide each, in the same preview",
                (st_next, st_back, st_same) == (2, 1, True),
                f"next={st_next} back={st_back} same preview={st_same}",
            )

            # decks that animate their slide's own style on every frame (D-1): a PageDown deck and a click-only deck —
            # what changes by itself must not pass for a step: each arrow turns exactly one slide
            def animated(kind):
                listen = (
                    "addEventListener('keydown',e=>{if(e.key==='PageDown'){e.preventDefault();go(i+1)}"
                    "else if(e.key==='PageUp'){e.preventDefault();go(i-1)}});"
                    if kind == "pgdn"
                    else "document.addEventListener('click',()=>go(i+1));"
                )
                return (
                    '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>움직이는 장</title><style>\n'
                    "html,body{margin:0;height:100%;font:24px sans-serif}.slide{position:absolute;inset:0;padding:60px;display:none;"
                    "outline:2px solid #9cf}.slide.on{display:block}\n</style></head><body>\n"
                    '<section class="slide on"><h1>첫 장</h1></section>\n<section class="slide"><h1>둘째 장</h1></section>\n'
                    '<section class="slide"><h1>셋째 장</h1></section>\n'
                    "<script>\nconst SL=[...document.querySelectorAll('.slide')];let i=0;\n"
                    "function go(n){i=Math.max(0,Math.min(SL.length-1,n));SL.forEach((s,k)=>s.classList.toggle('on',k===i))}\n"
                    f"{listen}\n"
                    "(function tick(){SL[i].style.outlineOffset=(performance.now()%9|0)+'px';requestAnimationFrame(tick)})();\n"
                    "</script></body></html>\n"
                )

            turned = {}
            for kind in ("pgdn", "click"):
                f = Path(data) / f"animated-{kind}.html"
                f.write_text(animated(kind), encoding="utf-8")
                doc_an, frame = upload(f)

                def an_now():
                    return view().evaluate("[...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')) + 1")

                seq = []
                for d in (1, 1, -1):
                    page.click(f'[data-turn="{d}"]')
                    want = (seq[-1] if seq else 1) + d
                    end = time.time() + 8
                    while an_now() != want and time.time() < end:
                        page.wait_for_timeout(150)
                    page.wait_for_timeout(500)  # (nothing more happens after it)
                    seq.append(an_now())
                turned[kind] = seq
            check(
                "decks that animate their slide's own style (a PageDown deck, a click-only deck): each arrow turns exactly one slide",
                turned == {"pgdn": [2, 3, 2], "click": [2, 3, 2]},
                str(turned),
            )

            # key decks that draw their steps a little after the key — in a promise (as a framework does) or inside a view
            # transition (D-2): in both tabs each arrow turns exactly one slide, in the same preview
            def stepped(how):
                apply = "Promise.resolve().then(f)" if how == "promise" else "(document.startViewTransition?document.startViewTransition(f):f())"
                return (
                    '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>늦게 그리는 단계</title><style>\n'
                    "html,body{margin:0;height:100%;font:24px sans-serif}.slide{position:absolute;inset:0;padding:60px;display:none}"
                    ".slide.on{display:block}.f{visibility:hidden}.f.shown{visibility:visible}\n</style></head><body>\n"
                    '<section class="slide on"><h1>첫 장</h1><p class="f">하나</p><p class="f">둘</p></section>\n'
                    '<section class="slide"><h1>둘째 장</h1><p class="f">셋</p></section>\n<section class="slide"><h1>셋째 장</h1></section>\n'
                    "<script>\nconst SL=[...document.querySelectorAll('.slide')];let i=0,st=0;const F=SL.map(s=>[...s.querySelectorAll('.f')]);\n"
                    "function paint(){SL.forEach((s,k)=>s.classList.toggle('on',k===i));F[i].forEach((f,k)=>f.classList.toggle('shown',k<st))}\n"
                    "function fwd(){if(st<F[i].length)st++;else if(i<SL.length-1){i++;st=0}paint()}\n"
                    "function back(){if(st>0)st--;else if(i>0){i--;st=F[i].length}paint()}\n"
                    "addEventListener('keydown',e=>{let f=e.key==='ArrowRight'?fwd:e.key==='ArrowLeft'?back:null;if(!f)return;e.preventDefault();"
                    + apply
                    + "});\n</script></body></html>\n"
                )

            later_steps = {}
            for how in ("promise", "transition"):
                f = Path(data) / f"stepped-{how}.html"
                f.write_text(stepped(how), encoding="utf-8")
                doc_ls, frame = upload(f)
                for tab_name in ("edit", "view"):
                    page.click(f'[data-tab="{tab_name}"]')
                    page.wait_for_timeout(300)
                    page.evaluate("() => { window.__shown = document.querySelector('iframe[data-frame]'); }")
                    seq = []
                    for d in (1, 1, -1, -1):
                        page.click(f'[data-turn="{d}"]')
                        page.wait_for_timeout(900)
                        seq.append(view().evaluate("[...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')) + 1"))
                    same = page.evaluate("() => window.__shown === document.querySelector('iframe[data-frame]')")
                    later_steps[f"{how}/{tab_name}"] = (seq, same)
                page.click('[data-tab="edit"]')
            check(
                "key decks that draw their steps in a promise or a view transition: each arrow turns exactly one slide, in "
                "both tabs, in the same preview",
                all(v == ([2, 3, 2, 1], True) for v in later_steps.values()) and len(later_steps) == 4,
                str(later_steps),
            )

            # decks that turn on a click heard by the document, or by the body's onclick: in 미리보기 a click on the
            # slide does not turn them either, while a button and an element with a pointer and a handler of its own
            # still work, and the arrows turn them
            def click_deck(how):
                body = '<body onclick="next()">' if how == "body" else "<body>"
                listen = "document.addEventListener('click', next);" if how == "document" else ""
                return (
                    '<!doctype html>\n<html lang="ko"><head><meta charset="utf-8"><title>누르면 넘김</title><style>\n'
                    "html,body{margin:0;height:100%;font:24px sans-serif}.slide{position:absolute;inset:0;padding:60px;display:none}"
                    ".slide.on{display:block}.go{cursor:pointer;padding:8px;background:#eee;display:inline-block}"
                    ".wide{position:absolute;left:50%;top:35%;width:45%;height:35%;background:#dde}\n"
                    f"</style></head>{body}\n"
                    '<section class="slide on"><h1>첫 장</h1><button id="cb" onclick="this.textContent = +this.textContent + 1; event.stopPropagation()">0</button>'
                    ' <span class="go" id="cg">0</span><div class="wide" id="cw"></div></section>\n'
                    '<section class="slide"><h1>둘째 장</h1><div class="wide"></div></section>\n<section class="slide"><h1>셋째 장</h1></section>\n'
                    "<script>\nconst SL=[...document.querySelectorAll('.slide')];let i=0;\n"
                    "function next(){i=Math.min(SL.length-1,i+1);SL.forEach((s,k)=>s.classList.toggle('on',k===i))}\n"
                    f"{listen}\n"
                    "document.getElementById('cg').addEventListener('click',e=>{e.currentTarget.textContent=+e.currentTarget.textContent+1;e.stopPropagation()});\n"
                    "</script></body></html>\n"
                )

            heard = {}
            for how in ("document", "body"):
                f = Path(data) / f"click-{how}.html"
                f.write_text(click_deck(how), encoding="utf-8")
                doc_cd, frame = upload(f)
                page.click('[data-tab="view"]')
                page.wait_for_timeout(400)

                def on_now():
                    return view().evaluate("[...document.querySelectorAll('.slide')].findIndex(s => s.classList.contains('on')) + 1")

                fb = page.locator("iframe[data-frame]").bounding_box()
                page.mouse.click(fb["x"] + fb["width"] * 0.6, fb["y"] + fb["height"] * 0.85)  # a bare spot
                page.wait_for_timeout(300)
                bare = on_now()
                frame.locator("#cb").click()
                frame.locator("#cg").click()
                page.wait_for_timeout(300)
                own = (frame.locator("#cb").inner_text(), frame.locator("#cg").inner_text(), on_now())
                page.click('[data-turn="1"]')
                page.wait_for_timeout(400)
                went = on_now()
                page.click('[data-turn="-1"]')  # such a deck only goes on: drawn again and walked on to slide 1
                end = time.time() + 8
                while on_now() != 1 and time.time() < end:
                    page.wait_for_timeout(200)
                back = on_now()
                page.click('[data-tab="edit"]')
                page.wait_for_timeout(400)
                frame.locator("#cw").click()  # the wide box under the point the arrow's click goes to: picked
                page.wait_for_timeout(300)
                page.click('[data-turn="1"]')
                page.wait_for_timeout(500)
                on_two = on_now()
                frame.locator(".slide.on .wide").click()  # a box on slide 2 picked, then ‹ (drawn again, walked on)
                page.wait_for_timeout(300)
                picked_before = page.is_visible("[data-picked]")
                page.click('[data-turn="-1"]')
                end = time.time() + 8
                while on_now() != 1 and time.time() < end:
                    page.wait_for_timeout(200)
                page.wait_for_timeout(600)
                heard[how] = (bare, own, went, back, on_two, (on_now(), picked_before, page.is_visible("[data-picked]")))
            check(
                "decks that turn on a click heard by the document or the body's onclick: no turn on a click in 미리보기; "
                "a button and a pointer element with its own handler work; › turns (also with an element picked "
                "under its click), ‹ goes back and lets go of what was picked on the slide left",
                heard
                == {
                    "document": (1, ("1", "1", 1), 2, 1, 2, (1, True, False)),
                    "body": (1, ("1", "1", 1), 2, 1, 2, (1, True, False)),
                },
                str(heard),
            )

            # two formats in a row on the same words (back on the slides document)
            page.goto(base + f"/docs/{doc_w}")
            expect(page.locator("iframe[data-frame][data-ready]")).to_be_attached(timeout=15000)
            frame = page.locator("iframe[data-frame]").content_frame
            page.wait_for_timeout(600)
            frame.locator("#s1 p").click()
            expect(frame.locator(".hpe-editing")).to_be_visible()
            # (a person's next selection cannot overtake a toolbar command; the check's scripted selection can, so it
            # waits as a hand would between steps)
            select_text("2026년")
            page.locator('input[data-cmd="foreColor"]').fill("#00aa00")
            page.wait_for_timeout(200)
            page.click('[data-cmd="bold"]')
            page.wait_for_timeout(200)
            select_text("12월")
            page.select_option('[data-cmd="fontSize"]', "1.25em")
            page.wait_for_timeout(200)
            page.click('[data-cmd="bold"]')
            page.wait_for_timeout(200)
            select_text("제품팀")
            page.select_option('[data-cmd="fontName"]', "Pretendard")
            page.wait_for_timeout(200)
            page.click('[data-cmd="italic"]')
            page.wait_for_timeout(200)
            page.click('[data-cmd="save"]')
            got = wait_source(doc_w, lambda t: "#00aa00" in t, "W3")
            line = next((ln for ln in got.splitlines() if "#00aa00" in ln), "")
            check(
                "V2f-B2: colour then bold, size then bold, typeface then italic — both formats each time",
                '<span style="color: #00aa00"><b>2026년</b></span>' in line
                and '<span style="font-size: 1.25em"><b>12월</b></span>' in line
                and '<span style="font-family: Pretendard"><i>제품팀</i></span>' in line,
                line,
            )

            # ── P: the smallest piece is picked, not the group it is in (as PowerPoint picks one shape) ──
            # a row of chips and a card whose number, title and line are boxes of their own, all in one block of text:
            # a click picks the piece under it and types in it; it moves, takes a new line and is deleted on its own
            pieces_file = Path(data) / "pieces.html"
            pieces_file.write_text(PIECES, encoding="utf-8")
            doc_p, frame = upload(pieces_file)

            def picked_now():
                return view().evaluate(
                    """() => { const s = document.querySelector('.hpe-sel'), e = document.querySelector('.hpe-editing');
                    const name = el => el ? (el.id ? '#' + el.id : el.tagName.toLowerCase() + '.' + (el.getAttribute('class') || '').split(' ').filter(c => !c.startsWith('hpe-')).join('.')) + ':' + el.textContent : null;
                    return { sel: name(s), open: e ? e.id : null, around: !!(e && e.classList.contains('hpe-around')),
                             marks: document.querySelectorAll('.hpe-sel').length }; }"""
                )

            frame.locator("#chips .chip", has_text="계획").hover()  # one dashed frame: on what a click would pick
            page.wait_for_timeout(200)
            p_hover = view().evaluate(
                """() => { const h = document.querySelector('hpe-hover'), c = [...document.querySelectorAll('.chip')][0];
                if (!h || getComputedStyle(h).display === 'none') return null;
                const a = h.getBoundingClientRect(), b = c.getBoundingClientRect();
                return [Math.round(a.left - b.left), Math.round(a.top - b.top), Math.round(a.width - b.width), Math.round(a.height - b.height),
                        getComputedStyle(document.querySelector('#chips')).outlineStyle]; }"""
            )
            check(
                "P0: the pointer over a chip frames that chip alone (not the row and the slide around it)",
                p_hover == [-2, -2, 4, 4, "none"],
                str(p_hover),
            )
            frame.locator("#chips .chip", has_text="개발").click()
            page.wait_for_timeout(300)
            p_chip = picked_now()
            expect(page.locator("[data-path]")).to_contain_text("span.chip", timeout=5000)
            p_path = page.locator("[data-path]").inner_text()
            page.keyboard.press("End")
            page.keyboard.type("X")
            frame.locator("#chips .chip", has_text="운영").click()  # in the open text: the caret moves, 운영 is picked
            page.wait_for_timeout(300)
            p_other = picked_now()
            page.click('[data-cmd="save"]')
            got_typed = wait_source(doc_p, lambda t: "개발X" in t, "P typed")
            frame.locator("#chips .chip", has_text="운영").click()  # (saved, not drawn again: still its own piece)
            page.wait_for_timeout(300)
            p_after_save = picked_now()
            page.keyboard.press("Escape")  # the text closes, 운영 stays picked
            v_p = server_label(doc_p)
            for _ in range(3):
                page.keyboard.press("ArrowRight")
            got_moved = wait_source(doc_p, lambda t: "translate" in t, "P moved")
            expect(page.locator("iframe[data-frame][data-ready]")).to_have_attribute("data-ready", str(v_p + 1), timeout=15000)
            page.wait_for_timeout(400)
            want_moved = PIECES.replace(">개발<", ">개발X<").replace(
                '<span class="chip">운영</span>', '<span class="chip" style="translate: 3px">운영</span>'
            )
            check(
                "P1: a click on a chip in a row of chips (one block of text) picks that chip and types in it; a click on "
                "another chip of the open text picks that one; after the save, a third click still picks the chip alone",
                p_chip == {"sel": "span.chip:개발", "open": "chips", "around": True, "marks": 1}
                and p_path.rstrip().endswith("span.chip")
                and p_other == {"sel": "span.chip:운영", "open": "chips", "around": True, "marks": 1}
                and p_after_save["sel"] == "span.chip:운영"
                and got_typed == PIECES.replace(">개발<", ">개발X<"),
                f"{p_chip} {p_path!r} {p_other} {p_after_save}",
            )
            check(
                "P2: the arrow keys move the picked chip alone: only its own translate is written, nothing of the "
                "editor's marks reaches the file",
                got_moved == want_moved and "hpe" not in got_moved,
                next((ln for ln in got_moved.splitlines() if 'id="chips"' in ln), ""),
            )
            frame.locator("#card b").click()
            page.wait_for_timeout(300)
            p_title = picked_now()
            page.keyboard.press("End")
            page.keyboard.press("Enter")  # in a piece: a new line in it, the card is not split in two
            page.keyboard.type("둘")
            page.click('[data-cmd="save"]')
            got_enter = wait_source(doc_p, lambda t: "둘" in t, "P enter")
            cb = frame.locator("#card").bounding_box()
            page.wait_for_timeout(300)
            frame.locator("#card").click(position={"x": cb["width"] - 12, "y": 34})  # beside the number: the card itself
            page.wait_for_timeout(300)
            p_card = picked_now()
            check(
                "P3: in a card, the title (a box of its own) is picked; Enter in it is a new line in the title, not a "
                "second card; a click on the card beside its pieces picks the card",
                p_title == {"sel": "b.:첫 단계", "open": "card", "around": True, "marks": 1}
                and got_enter == want_moved.replace("<b>첫 단계</b>", "<b>첫 단계<br>둘</b>")
                and p_card["sel"] == "#card:1첫 단계둘설명 글" and p_card["around"] is False,
                f"{p_title} {p_card} {next((ln for ln in got_enter.splitlines() if 'id=\"card\"' in ln), '')}",
            )
            page.keyboard.press("Escape")
            page.keyboard.press("Escape")
            v_p = server_label(doc_p)
            frame.locator("#chips .chip", has_text="계획").click(button="right")
            expect(page.locator("[data-menu]")).to_be_visible(timeout=5000)
            page.click('[data-menu-do="del"]')
            got_del = wait_source(doc_p, lambda t: "계획" not in t, "P del")
            expect(page.locator("iframe[data-frame][data-ready]")).to_have_attribute("data-ready", str(v_p + 1), timeout=15000)
            page.wait_for_timeout(400)
            frame.locator("#chips .chip", has_text="개발X").click()  # (drawn again: its text as the source has it)
            page.wait_for_timeout(300)
            page.keyboard.type("Z")
            page.keyboard.press("Escape")  # typing taken back: the chip stays picked
            page.wait_for_timeout(300)
            p_back = picked_now()
            check(
                "P4: right-click → 삭제 on a chip deletes that chip alone; Escape after typing in a chip takes the "
                "typing back and keeps the chip picked",
                got_del == got_enter.replace('<span class="chip">계획</span>', "")
                and p_back == {"sel": "span.chip:개발X", "open": None, "around": False, "marks": 1}
                and source(doc_p) == got_del,
                f"{p_back} {next((ln for ln in got_del.splitlines() if 'id=\"chips\"' in ln), '')}",
            )
            page.screenshot(path=str(out / "P-pieces.png"))
            page.keyboard.press("Escape")

            # ── D: the parts of a drawing (an svg chart) are picked, moved and typed in one by one ──
            drawing_file = Path(data) / "drawing.html"
            drawing_file.write_text(DRAWING, encoding="utf-8")
            doc_d, frame = upload(drawing_file)
            title = frame.locator("#chart > text").first
            title.hover()  # (the slide takes no clicks: the drawing's parts still take the pointer in 편집)
            page.wait_for_timeout(200)
            d_hover = view().evaluate(
                """() => { const h = document.querySelector('hpe-hover'), t = document.querySelector('#chart > text');
                if (!h || getComputedStyle(h).display === 'none') return null;
                const a = h.getBoundingClientRect(), b = t.getBoundingClientRect();
                return [Math.round(a.left - b.left), Math.round(a.top - b.top), Math.round(a.width - b.width), Math.round(a.height - b.height)]; }"""
            )
            title.click()
            page.wait_for_timeout(300)
            d_pick = picked_now()
            expect(page.locator("[data-path]")).to_contain_text("svg.sv", timeout=5000)
            d_path = page.locator("[data-path]").inner_text()
            check(
                "D0: in an svg chart the pointer frames one text of it, and a click picks that text (not the whole "
                "drawing), on a slide that takes no clicks",
                d_hover == [-2, -2, 4, 4] and d_pick["sel"] == "text.:누적 CSM 적립액" and d_path.rstrip().endswith("text"),
                f"{d_hover} {d_pick} {d_path!r}",
            )
            v_d = server_label(doc_d)
            tb = title.bounding_box()
            x0, y0 = tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2
            page.mouse.move(x0, y0)
            page.mouse.down()
            page.mouse.move(x0 + 20, y0 + 10, steps=4)
            page.mouse.move(x0 + 40, y0 + 20, steps=4)
            page.mouse.up()
            got_d = wait_source(doc_d, lambda t: "translate" in t, "D moved")
            expect(page.locator("iframe[data-frame][data-ready]")).to_have_attribute("data-ready", str(v_d + 1), timeout=15000)
            page.wait_for_timeout(400)
            m = re.search(r' style="translate: (-?[\d.]+)px (-?[\d.]+)px"', got_d)
            d_moved = picked_now()
            check(
                "D1: dragging the chart's title moves the title alone: its own translate, in the drawing's units "
                "(twice the screen's here), nothing else of the file changes, and it stays picked",
                bool(m)
                and abs(float(m.group(1)) - 2 * float(m.group(2))) < 2
                and float(m.group(1)) > 40
                and got_d.replace(m.group(0), "", 1) == DRAWING
                and d_moved["sel"] == "text.:누적 CSM 적립액",
                f"{m.group(0) if m else got_d[:200]} {d_moved}",
            )
            tb = title.bounding_box()
            page.mouse.dblclick(tb["x"] + tb["width"] / 2, tb["y"] + tb["height"] / 2)
            box = view().locator("input[data-hpe]")
            expect(box).to_be_visible(timeout=5000)
            d_box = box.input_value()
            page.keyboard.press("Control+A")
            page.keyboard.type("누적 CSM 잔액 & 합계")
            page.keyboard.press("Enter")
            got_t = wait_source(doc_d, lambda t: "잔액" in t, "D typed")
            page.wait_for_timeout(300)
            check(
                "D2: a double click on the chart's title opens a box over it with its words; what is typed there and "
                "Enter write only the letters between the title's tags",
                d_box == "누적 CSM 적립액"
                and got_t == got_d.replace(">누적 CSM 적립액<", ">누적 CSM 잔액 &amp; 합계<")
                and view().locator("input[data-hpe]").count() == 0,
                f"{d_box!r} {next((ln for ln in got_t.splitlines() if '잔액' in ln), '')}",
            )
            # right after typing (not drawn again): a bare spot of the drawing picks the drawing, and it is dragged
            v_d = server_label(doc_d)
            cb = frame.locator("#chart").bounding_box()
            x0, y0 = cb["x"] + cb["width"] - 40, cb["y"] + cb["height"] / 2
            page.mouse.click(x0, y0)
            expect(page.locator("[data-picked-tag]")).to_have_text("<svg>", timeout=10000)
            page.wait_for_timeout(300)
            page.mouse.move(x0, y0)
            page.mouse.down()
            page.mouse.move(x0, y0 + 6, steps=3)
            page.mouse.move(x0, y0 + 12, steps=3)
            page.mouse.up()
            got_svg = wait_source(doc_d, lambda t: 'aria-label="차트" style=' in t, "D svg moved")
            expect(page.locator("iframe[data-frame][data-ready]")).to_have_attribute("data-ready", str(v_d + 1), timeout=15000)
            page.wait_for_timeout(400)
            ms = re.search(r'aria-label="차트"( style="translate: 0px [\d.]+px")>', got_svg)
            check(
                "D3: right after a text of the chart was typed in, a bare spot of the chart picks the whole chart, and "
                "dragging it moves it (its fingerprint followed the typing: no 'the document changed' refusal)",
                bool(ms) and got_svg == got_t.replace('aria-label="차트">', 'aria-label="차트"' + ms.group(1) + ">"),
                next((ln for ln in got_svg.splitlines() if "<svg" in ln), ""),
            )
            pill_rect = frame.locator("#pill rect")
            pill_text = frame.locator("#pill text")
            rb = pill_rect.bounding_box()
            page.mouse.click(rb["x"] + 12, rb["y"] + rb["height"] / 2)  # the pill's rim, beside its word
            page.wait_for_timeout(300)
            d_rect = picked_now()
            pb = pill_text.bounding_box()
            page.mouse.click(pb["x"] + pb["width"] / 2, pb["y"] + pb["height"] / 2)  # its word, over the picked rect
            page.wait_for_timeout(300)
            d_word = picked_now()
            page.locator("[data-path] .path-step", has_text="g.f").click()
            page.wait_for_timeout(400)
            d_group = picked_now()
            page.mouse.click(pb["x"] + pb["width"] / 2, pb["y"] + pb["height"] / 2)  # inside the picked group: its part
            page.wait_for_timeout(300)
            d_into = picked_now()
            page.click('[data-op="props"]')
            page.wait_for_timeout(200)
            d_props = page.evaluate(
                "() => [...document.querySelectorAll('[data-props] .prop')].filter(r => !r.hidden).map(r => r.querySelector('label').textContent)"
            )
            d_insert = page.locator("[data-insert]").is_visible()
            page.click("[data-props-close]")
            check(
                "D4: in the chart, the pill's rim picks its rect, its word (drawn over the picked rect) picks the word, "
                "the path bar picks the pill's group, and a click inside the picked group picks the part there; a part "
                "of a drawing has its colours as properties and nothing to insert into it",
                d_rect["sel"] == "rect.:" and d_word["sel"] == "text.:감독규제"
                and "".join(d_group["sel"].split()) == "#pill:감독규제" and d_into["sel"] == "text.:감독규제"
                and d_props == ["채움색", "선 색"] and d_insert is False,
                f"{d_rect} {d_word} {d_group} {d_into} {d_props} insert={d_insert}",
            )
            v_d = server_label(doc_d)
            frame.locator("#chart circle").click(button="right")
            expect(page.locator("[data-menu]")).to_be_visible(timeout=5000)
            page.click('[data-menu-do="del"]')
            got_c = wait_source(doc_d, lambda t: "<circle" not in t, "D del")
            expect(page.locator("iframe[data-frame][data-ready]")).to_have_attribute("data-ready", str(v_d + 1), timeout=15000)
            check(
                "D5: right-click → 삭제 on a dot of the chart deletes that dot alone (its line)",
                got_c == got_svg.replace('  <circle cx="80" cy="380" r="7" fill="#eef0f3"/>\n', "") and "hpe" not in got_c,
                str(len(got_svg) - len(got_c)),
            )
            page.screenshot(path=str(out / "D-drawing.png"))
            page.keyboard.press("Escape")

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
