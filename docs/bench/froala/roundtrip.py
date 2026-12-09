"""Froala round trip: set a whole HTML document, make no edit, read it back, compare with the original.

Loads Froala from jsDelivr (pinned version) in headless Chromium (playwright 1.62 of the project), with the
CodeMirror 5 files the Code View plugin docs ask for. For each input x config:
  editor.html.set(src) in the initialized callback, wait, editor.html.get(), editor.html.get(true),
  then Code View on: editor.codeView.get(), Code View off again: editor.html.get().
Writes out-*.html, diff-*.txt, results.json and screenshots next to this file.
usage: uv run python docs/bench/froala/roundtrip.py
"""

import difflib
import json
import re
import sys
import time
from html.parser import HTMLParser
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
FIXTURE = ROOT / "tests" / "fixtures" / "cardnews.html"
VER = "5.6.1"
ORIGIN = "http://froala-bench.test"

HOST = f"""<!doctype html><html><head><meta charset="utf-8"><title>froala bench host</title>
<link rel="stylesheet" href="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.3.0/codemirror.min.css">
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.3.0/codemirror.min.js"></script>
<script src="https://cdnjs.cloudflare.com/ajax/libs/codemirror/5.3.0/mode/xml/xml.min.js"></script>
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/froala-editor@{VER}/css/froala_editor.pkgd.min.css">
<script src="https://cdn.jsdelivr.net/npm/froala-editor@{VER}/js/froala_editor.pkgd.min.js"></script>
</head><body style="margin:0"><div id="ed"></div></body></html>"""

CONFIGS = {
    # what a plain embed does
    "default": {},
    # what the docs say for a whole document (Full Page example: only fullPage: true)
    "fullpage": {"fullPage": True},
    # the most permissive settings the options docs offer (htmlAllowedEmptyTags takes CSS selectors, not
    # patterns: [".*"] throws in init, so its default, which already keeps empty script/style, stays)
    "fullpage-permissive": {
        "fullPage": True,
        "htmlUntouched": True,
        "htmlRemoveTags": [],
        "htmlAllowedTags": [".*"],
        "htmlAllowedAttrs": [".*"],
        "htmlAllowComments": True,
    },
}

JS_RUN = """
async ([opts, src]) => {
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  if (window.__ed) { try { window.__ed.destroy(); } catch (e) {} window.__ed = null; }
  document.getElementById('ed').outerHTML = '<div id="ed"></div>';
  const t0 = performance.now();
  const ed = await new Promise((res, rej) => {
    let e;
    const to = setTimeout(() => rej('init timeout'), 20000);
    e = new FroalaEditor('#ed', opts, function () { const me = this; setTimeout(() => { clearTimeout(to); res(e || me); }, 0); });
  });
  ed.html.set(src);
  await sleep(1500);
  const out = { init_ms: Math.round(performance.now() - t0) };
  out.get = ed.html.get();
  out.get_keep_markers = ed.html.get(true);
  out.iframe = !!document.querySelector('#ed iframe, .fr-iframe');
  const fr = document.querySelector('iframe.fr-iframe');
  const ran = (d) => d ? { li_sup: d.querySelectorAll('li sup').length, trend_bars: d.querySelectorAll('#trend i').length,
                           scripts: d.querySelectorAll('script').length } : null;
  // did the document's own script run inside the editing surface? (it draws #trend bars and turns [^1] into <sup>)
  out.script_ran_after_set = ran(fr ? fr.contentDocument : document.querySelector('#ed .fr-element'));
  out.toolbar_buttons = Array.from(document.querySelectorAll('.fr-toolbar button[data-cmd]')).map(b => b.getAttribute('data-cmd'));
  out.banner = Array.from(document.querySelectorAll('.fr-wrapper > div, .fr-second-toolbar *, a[href*="froala"]'))
                 .map(n => (n.innerText || '').trim()).filter(Boolean).slice(0, 5);
  window.__ed = ed;
  return out;
}
"""

JS_CODEVIEW = """
async () => {
  const sleep = (ms) => new Promise(r => setTimeout(r, ms));
  const ed = window.__ed; const out = {};
  ed.codeView.toggle(); await sleep(800);
  out.codeview_active = ed.codeView.isActive();
  out.codeview = ed.codeView.get();
  ed.codeView.toggle(); await sleep(800);
  out.after_codeview = ed.html.get();
  const fr = document.querySelector('iframe.fr-iframe');
  const d = fr ? fr.contentDocument : document.querySelector('#ed .fr-element');
  out.script_ran_after_codeview = { li_sup: d.querySelectorAll('li sup').length, trend_bars: d.querySelectorAll('#trend i').length,
                                    scripts: d.querySelectorAll('script').length };
  return out;
}
"""


def variant(src: str) -> str:
    """The fixture plus what it lacks: HTML comments, a custom element, unusual attribute order."""
    s = src.replace("<head>\n", "<head>\n<!-- head comment: 원본 주석 -->\n", 1)
    s = s.replace('<div class="deck" id="deck">', '<!-- body comment -->\n<div class="deck" id="deck">', 1)
    s = s.replace(
        '<p class="date">2026.10.01 · 12호</p>',
        '<p class="date">2026.10.01 · 12호</p>\n    <my-badge data-k="v" lang="en">custom</my-badge>\n'
        '    <a title="t" href="#refs" class="more" data-n="1">근거 보기</a>',
        1,
    )
    return s


class Tags(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.tags, self.text, self.skip = [], [], 0

    def handle_starttag(self, tag, attrs):
        self.tags.append((tag, [a for a, _ in attrs], dict(attrs)))
        if tag in ("script", "style"):
            self.skip += 1

    def handle_endtag(self, tag):
        if tag in ("script", "style") and self.skip:
            self.skip -= 1

    def handle_data(self, d):
        if not self.skip:
            self.text.append(d)


def blocks(tag, s):
    return re.findall(rf"<{tag}\b[^>]*>(.*?)</{tag}>", s, re.S | re.I)


def measure(orig: str, out: str) -> dict:
    r = {"bytes_orig": len(orig.encode()), "bytes_out": len(out.encode()), "identical": orig == out}
    r["doctype"] = bool(re.match(r"\s*<!doctype", out, re.I))
    r["html_lang_ko"] = bool(re.search(r"<html[^>]*lang=\"ko\"", out))
    ho, hn = re.search(r"<head>(.*?)</head>", orig, re.S), re.search(r"<head[^>]*>(.*?)</head>", out, re.S)
    r["head_present"] = bool(hn)
    r["head_identical"] = bool(hn) and ho.group(1) == hn.group(1)
    r["meta_count"] = [len(re.findall(r"<meta\b", orig)), len(re.findall(r"<meta\b", out))]
    r["title"] = (re.findall(r"<title>(.*?)</title>", out, re.S) or [None])[0]
    so, sn = blocks("script", orig), blocks("script", out)
    r["script_blocks"] = [len(so), len(sn)]
    r["script_bodies_identical"] = len(so) == len(sn) and all(a == b for a, b in zip(so, sn))
    yo, yn = blocks("style", orig), blocks("style", out)
    r["style_blocks"] = [len(yo), len(yn)]
    r["style_bodies_identical"] = len(yo) == len(yn) and all(a == b for a, b in zip(yo, yn))
    r["comments"] = [len(re.findall(r"<!--.*?-->", orig, re.S)), len(re.findall(r"<!--.*?-->", out, re.S))]
    do = re.findall(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]+", orig)
    dn = re.findall(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=]+", out)
    r["data_uris"] = [len(do), len(dn)]
    r["data_uris_identical"] = sorted(do) == sorted(dn)
    r["markers_[^1]"] = [orig.count("[^1]"), out.count("[^1]")]
    r["sup_links"] = [orig.count("<sup>"), out.count("<sup>")]
    r["froala_traces"] = {k: out.count(k) for k in ("fr-", "data-fr", "contenteditable", "Froala", "froala")}
    r["my_badge"] = [orig.count("<my-badge"), out.count("<my-badge")]
    po, pn = Tags(), Tags()
    po.feed(orig)
    pn.feed(out)
    r["text_identical_ws_collapsed"] = re.sub(r"\s+", " ", "".join(po.text)).strip() == re.sub(
        r"\s+", " ", "".join(pn.text)
    ).strip()
    sm = difflib.SequenceMatcher(None, [t for t, _, _ in po.tags], [t for t, _, _ in pn.tags], autojunk=False)
    order, values, dropped, added, examples = 0, 0, 0, 0, []
    for a, b, n in sm.get_matching_blocks():
        for i in range(n):
            t, ao, do_ = po.tags[a + i]
            _, an, dn_ = pn.tags[b + i]
            common_o = [x for x in ao if x in an]
            common_n = [x for x in an if x in ao]
            lost, new = [x for x in ao if x not in an], [x for x in an if x not in ao]
            changed = [x for x in common_o if do_[x] != dn_[x]]
            order += common_o != common_n
            values += bool(changed)
            dropped += len(lost)
            added += len(new)
            if (common_o != common_n or lost or new or changed) and len(examples) < 12:
                examples.append({"tag": t, "orig_attrs": ao, "out_attrs": an, "lost": lost, "new": new,
                                 "changed": {k: [do_[k][:60], (dn_[k] or "")[:60]] for k in changed}})
    r["tags"] = [len(po.tags), len(pn.tags)]
    r["tag_seq_ratio"] = round(sm.ratio(), 3)
    r["attrs"] = {"order_changed": order, "value_changed": values, "dropped": dropped, "added": added,
                  "examples": examples}
    r["whitespace_identical_after_collapse"] = re.sub(r"\s+", " ", orig).strip() == re.sub(r"\s+", " ", out).strip()
    r["lines"] = [orig.count("\n") + 1, out.count("\n") + 1]
    return r


def short(s: str) -> str:
    return re.sub(r"base64,[A-Za-z0-9+/=]{80,}", lambda m: f"base64,<{len(m.group())} chars>", s)


def main():
    src = FIXTURE.read_text(encoding="utf-8")
    var = variant(src)
    (HERE / "variant-input.html").write_text(var, encoding="utf-8")
    inputs = {"cardnews": src, "variant": var}
    results = {"froala_version": VER, "fixture": str(FIXTURE.relative_to(ROOT)), "runs": {}}
    console = []
    with sync_playwright() as p:
        browser = p.chromium.launch()
        page = browser.new_page(viewport={"width": 1280, "height": 900})
        page.on("console", lambda m: console.append(f"{m.type}: {m.text}"[:300]))
        page.on("pageerror", lambda e: console.append(f"pageerror: {e}"[:300]))
        # a real http origin: on about:blank Froala's init throws (document.cookie access denied)
        page.route(f"{ORIGIN}/**", lambda route: route.fulfill(
            status=200 if route.request.url == f"{ORIGIN}/" else 404,
            content_type="text/html; charset=utf-8", body=HOST if route.request.url == f"{ORIGIN}/" else ""))
        page.goto(f"{ORIGIN}/", wait_until="networkidle")
        if not page.evaluate("typeof FroalaEditor") == "function":
            sys.exit("FroalaEditor did not load")
        results["froala_runtime_version"] = page.evaluate("FroalaEditor.VERSION || null")
        for iname, isrc in inputs.items():
            for cname, opts in CONFIGS.items():
                if iname == "variant" and cname == "default":
                    continue
                key = f"{cname}--{iname}"
                t = time.time()
                run = page.evaluate(JS_RUN, [opts, isrc])
                if iname == "cardnews" and cname == "fullpage-permissive":
                    page.screenshot(path=str(HERE / "screenshot-permissive.png"))
                if iname == "cardnews" and cname == "fullpage":
                    page.screenshot(path=str(HERE / "screenshot-fullpage-toolbar.png"))
                    try:
                        page.frame_locator("iframe.fr-iframe").locator("img.logo").click(timeout=5000)
                        page.wait_for_timeout(800)
                        page.screenshot(path=str(HERE / "screenshot-image-popup.png"))
                        run["image_popup_buttons"] = page.evaluate(
                            "Array.from(document.querySelectorAll('.fr-popup.fr-active button[data-cmd]'))"
                            ".map(b => b.getAttribute('data-cmd'))")
                        run["image_resizer_visible"] = page.evaluate(
                            "!!document.querySelector('.fr-image-resizer.fr-active')")
                    except Exception as e:  # noqa: BLE001
                        run["image_popup_error"] = str(e)[:200]
                cv = page.evaluate(JS_CODEVIEW)
                run.update(cv)
                run["wall_s"] = round(time.time() - t, 2)
                (HERE / f"out-{key}.html").write_text(run["get"], encoding="utf-8")
                (HERE / f"out-{key}-codeview.html").write_text(run["codeview"], encoding="utf-8")
                (HERE / f"out-{key}-after-codeview.html").write_text(run["after_codeview"], encoding="utf-8")
                diff = difflib.unified_diff(short(isrc).splitlines(), short(run["get"]).splitlines(),
                                            "original", f"html.get() {key}", lineterm="", n=1)
                (HERE / f"diff-{key}.txt").write_text("\n".join(diff) + "\n", encoding="utf-8")
                rec = {
                    "options": opts,
                    "init_ms": run["init_ms"],
                    "iframe": run["iframe"],
                    "script_ran_after_set": run["script_ran_after_set"],
                    "script_ran_after_codeview": run["script_ran_after_codeview"],
                    "html.get": measure(isrc, run["get"]),
                    "html.get(true) == html.get()": run["get_keep_markers"] == run["get"],
                    "codeView.get": measure(isrc, run["codeview"]),
                    "html.get after code view round trip == before": run["after_codeview"] == run["get"],
                    "html.get after code view": measure(isrc, run["after_codeview"]),
                }
                for k in ("image_popup_buttons", "image_resizer_visible", "image_popup_error"):
                    if k in run:
                        rec[k] = run[k]
                if key == "fullpage--cardnews":
                    results["toolbar_buttons_default"] = run["toolbar_buttons"]
                    results["banner_text"] = run["banner"]
                results["runs"][key] = rec
                g = rec["html.get"]
                print(f"{key:32s} identical={g['identical']} bytes {g['bytes_orig']}->{g['bytes_out']} "
                      f"doctype={g['doctype']} head={g['head_present']}/{g['head_identical']} "
                      f"script={g['script_blocks']} style={g['style_blocks']} comments={g['comments']} "
                      f"data={g['data_uris']}/{g['data_uris_identical']} [^1]={g['markers_[^1]']} "
                      f"sup={g['sup_links']} attrs(order/val/drop/add)={g['attrs']['order_changed']}/"
                      f"{g['attrs']['value_changed']}/{g['attrs']['dropped']}/{g['attrs']['added']} "
                      f"text_same={g['text_identical_ws_collapsed']} traces={g['froala_traces']}")
        browser.close()
    results["console"] = console[:40]
    (HERE / "results.json").write_text(json.dumps(results, ensure_ascii=False, indent=1), encoding="utf-8")


if __name__ == "__main__":
    main()
