"""GrapesJS round-trip benchmark (no edit): load a page, export, compare with the original.

Run from the project folder:
    uv run python docs/bench/grapesjs/run_grapesjs.py [--version 0.23.9]

Loads grapesjs from jsDelivr into headless Chromium (playwright 1.62.0 from the
project env), imports each input the way the docs say (projectData.pages[].component
= HTML string), makes no edit, exports getHtml()/getCss()/getProjectData() and
compares with the original. Writes everything under ./out/ next to this file.
"""

import argparse
import difflib
import hashlib
import json
import re
from html.parser import HTMLParser
from pathlib import Path

from playwright.sync_api import sync_playwright

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]  # project folder
OUT = HERE / "out"
INPUTS = {
    "cardnews": ROOT / "tests/fixtures/cardnews.html",
    "probe": HERE / "probe-extra.html",
}
# "default": the docs' way with no options. "preserve": every parser option the docs
# offer for keeping more of the source (scripts, on* attrs, js: urls, document mode,
# whitespace text nodes).
VARIANTS = {
    "default": {},
    "preserve": {
        "parser": {
            "optionsHtml": {
                "allowScripts": True,
                "allowUnsafeAttr": True,
                "allowUnsafeAttrValue": True,
                "detectDocument": True,
                "keepEmptyTextNodes": True,
            }
        }
    },
}
# "preserve_postcss": the same plus the official CSS parser plugin the docs recommend for
# imported CSS (guides/Custom-CSS-parser.md), loaded from jsDelivr.
VARIANTS["preserve_postcss"] = {**VARIANTS["preserve"], "plugins": ["grapesjs-parser-postcss"]}
POSTCSS = '<script src="https://cdn.jsdelivr.net/npm/grapesjs-parser-postcss@1.0.3/dist/index.js"></script>'

HOST = """<!doctype html><html><head><meta charset="utf-8">
<link rel="stylesheet" href="https://cdn.jsdelivr.net/npm/grapesjs@{v}/dist/css/grapes.min.css">
<script src="https://cdn.jsdelivr.net/npm/grapesjs@{v}/dist/grapes.min.js"></script>
{extra}<style>html,body{{margin:0;height:100%}}#gjs{{height:100vh}}</style></head>
<body><div id="gjs"></div></body></html>"""

INIT_JS = """async ({html, opts}) => {
  const editor = grapesjs.init({
    container: '#gjs', height: '100%', storageManager: false, telemetry: false,
    projectData: { pages: [{ component: html }] },
    ...opts,
  });
  await new Promise(r => editor.onReady(r));
  await new Promise(r => setTimeout(r, 800));  // let canvas scripts (if any) run
  window.editor = editor;
  const doc = editor.Canvas.getDocument();
  const wrp = editor.getWrapper();
  return {
    version: grapesjs.version,
    html: editor.getHtml(),
    htmlAsDoc: editor.getHtml({ asDocument: true }),
    css: editor.getCss(),
    cssKeepUnused: editor.getCss({ keepUnusedStyles: true }),
    cssNoProtected: editor.getCss({ avoidProtected: true }),
    project: JSON.parse(JSON.stringify(editor.getProjectData())),
    wrapperDoctype: wrp.doctype,
    headHtml: wrp.head ? wrp.head.toHTML() : null,
    canvas: {
      trendBars: doc.querySelectorAll('#trend i').length,
      supLinks: doc.querySelectorAll('sup a').length,
      scriptsInCanvasDom: doc.querySelectorAll('body script').length,
      bodyHasLiteralMarker: doc.body.innerHTML.includes('[^1]'),
      headTitle: doc.title,
    },
    hasUndoAfterLoad: editor.UndoManager.hasUndo(),
    ui: {
      panels: editor.Panels.getPanels().map(p => ({ id: p.id,
        buttons: p.get('buttons').map(b => b.id + (b.get('command') ? ':' + b.get('command') : '')) })),
      devices: editor.Devices.getDevices().map(d => d.getName ? d.getName() : d.id),
      styleSectors: editor.StyleManager.getSectors().map(s => s.getName()),
      blocks: editor.Blocks.getAll().length,
      rteActions: editor.RichTextEditor.getAll().map(a => a.name),
      keymaps: Object.keys(editor.Keymaps.getAll()),
      componentTypes: editor.Components.getTypes().map(t => t.id),
    },
  };
}"""

UI_JS = """async () => {
  const editor = window.editor;
  const out = {};
  // select the 2nd card's h2 through the API and read the default toolbar / traits
  const h2 = editor.getWrapper().find('section.card h2')[1];
  editor.select(h2);
  out.selectedName = h2.getName();
  out.selectedToolbar = (h2.get('toolbar') || []).map(t => typeof t.command === 'string' ? t.command : 'fn');
  out.selectedTraits = h2.getTraits().map(t => t.getName());
  out.selectedType = h2.get('type');
  return out;
}"""


class Walk(HTMLParser):
    """Element start tags (tag + ordered attrs), comments, text nodes, in document order."""

    def __init__(self):
        super().__init__(convert_charrefs=False)
        self.elems, self.comments, self.texts = [], [], []

    def handle_starttag(self, tag, attrs):
        self.elems.append((tag, attrs))

    handle_startendtag = handle_starttag

    def handle_comment(self, data):
        self.comments.append(data)

    def handle_data(self, data):
        if self.lasttag not in ("style", "script"):
            self.texts.append(data)


def walk(s):
    w = Walk()
    w.feed(s)
    return w


def scripts(s):
    return re.findall(r"<script\b[^>]*>(.*?)</script>", s, re.S | re.I)


def data_uris(s):
    return [hashlib.sha1(m.encode()).hexdigest()[:10] + f"/{len(m)}" for m in re.findall(r"data:[a-z0-9/+.-]+;base64,[A-Za-z0-9+/=]+", s)]


def elide(s):
    return re.sub(r"(base64,)[A-Za-z0-9+/=]{60,}", r"\1<...>", s)


def compare(orig, res):
    exp_html = res["html"]
    exp_all = exp_html + "\n" + res["css"]
    o, e = walk(orig), walk(exp_html)
    # attribute order/values on elements matched by tag sequence
    sm = difflib.SequenceMatcher(a=[t for t, _ in o.elems], b=[t for t, _ in e.elems], autojunk=False)
    matched = reorder = added = removed = changed = 0
    examples = []
    for a0, b0, n in sm.get_matching_blocks():
        for k in range(n):
            (tag, oa), (_, ea) = o.elems[a0 + k], e.elems[b0 + k]
            matched += 1
            on, en = [x for x, _ in oa], [x for x, _ in ea]
            od, ed = dict(oa), dict(ea)
            common_o = [x for x in on if x in en]
            common_e = [x for x in en if x in on]
            flags = []
            if common_o != common_e:
                reorder += 1
                flags.append(f"order {on} -> {en}")
            if set(en) - set(on):
                added += 1
                flags.append(f"added {sorted(set(en) - set(on))}")
            if set(on) - set(en):
                removed += 1
                flags.append(f"removed {sorted(set(on) - set(en))}")
            diffv = [x for x in on if x in ed and od[x] != ed[x]]
            if diffv:
                changed += 1
                flags.append(f"value changed {diffv}: {[elide(str(od[x]))[:60] for x in diffv]} -> {[elide(str(ed[x]))[:60] for x in diffv]}")
            if flags and len(examples) < 12:
                examples.append(f"<{tag}> " + "; ".join(flags))
    o_tags = [t for t, _ in o.elems]
    e_tags = [t for t, _ in e.elems]
    lost_tags = sorted(set(o_tags) - set(e_tags))
    new_tags = sorted(set(e_tags) - set(o_tags))
    orig_scripts, exp_scripts = scripts(orig), scripts(exp_html)
    title = re.search(r"<title>(.*?)</title>", orig, re.S)
    ws_only_o = sum(1 for t in o.texts if not t.strip())
    ws_only_e = sum(1 for t in e.texts if not t.strip())
    norm = lambda s: re.sub(r"\s+", "", s)  # noqa: E731
    o_text = norm("".join(o.texts))
    e_text = norm("".join(e.texts))
    o_body = orig.split("<body", 1)[-1] if "<body" in orig else orig
    return {
        "bytes_identical": orig == exp_html,
        "bytes": {"original": len(orig.encode()), "getHtml": len(exp_html.encode()), "getCss": len(res["css"].encode())},
        "doctype_in_getHtml": exp_html.lower().startswith("<!doctype"),
        "head_in_getHtml": "<head" in exp_html.lower(),
        "title_kept_in_getHtml": bool(title) and title.group(0) in exp_html,
        "meta_tags": {"original": orig.lower().count("<meta"), "getHtml": exp_html.lower().count("<meta")},
        "head_model_html": elide(res["headHtml"] or "")[:400],
        "wrapper_doctype": res["wrapperDoctype"],
        "html_tag_attrs_in_getHtml": re.findall(r"<html[^>]*>", exp_html)[:1],
        "scripts": {
            "original": len(orig_scripts),
            "getHtml": len(exp_scripts),
            "identical_bodies": [s in exp_scripts for s in orig_scripts],
        },
        "comments": {"original": len(o.comments), "getHtml": len(e.comments), "kept": [c in e.comments for c in o.comments]},
        "data_uris": {
            "original": data_uris(orig),
            "in_getHtml": data_uris(exp_html),
            "in_getCss": data_uris(res["css"]),
            "all_kept_somewhere": all(d in data_uris(exp_all) for d in data_uris(orig)),
        },
        "marker_[^1]": {"original": orig.count("[^1]"), "getHtml": exp_html.count("[^1]")},
        "elements": {"original": len(o.elems), "getHtml": len(e.elems), "matched_by_tag_seq": matched,
                     "lost_tag_names": lost_tags, "new_tag_names": new_tags},
        "attributes": {"reordered": reorder, "with_added_attrs": added, "with_removed_attrs": removed,
                       "with_changed_values": changed, "examples": examples},
        "whitespace": {
            "ws_only_text_nodes": {"original": ws_only_o, "getHtml": ws_only_e},
            "newlines": {"original_body": o_body.count("\n"), "getHtml": exp_html.count("\n")},
            "visible_text_equal_ignoring_ws": o_text == e_text,
        },
        "css": {
            "protected_css_prefixed": res["css"].startswith("* { box-sizing: border-box; }"),
            "font_face_kept": "@font-face" in res["css"],
            "root_vars_kept": "--accent" in res["css"],
            "aspect_ratio_kept": "aspect-ratio" in res["css"],
            "getCss_equals_keepUnused": res["css"] == res["cssKeepUnused"],
        },
    }


STYLE_PROBE_JS = """() => {
  const pick = (sel, props) => { const el = document.querySelector(sel); if (!el) return null;
    const cs = getComputedStyle(el); return Object.fromEntries(props.map(p => [p, cs.getPropertyValue(p)])); };
  return {
    'body': pick('body', ['background-color', 'margin-top']),
    '.cover': pick('.cover', ['background-color', 'color']),
    '.card:not(.cover)': pick('.card:not(.cover)', ['background-color', 'border-top-left-radius']),
    '.fig i': pick('.fig i', ['background-color', 'flex-grow']),
    'li span': pick('li span', ['color']),
    'p (box-sizing)': pick('p', ['box-sizing']),
    'main': pick('main', ['color', 'padding-top']),
  };
}"""


def serve(body, ctype):
    # one-argument handler: playwright passes (route, request) to two-argument callables
    return lambda route: route.fulfill(body=body, content_type=ctype)


def rebuild(html, css):
    """One file from getHtml + getCss, the way a user would save it: CSS in a <style> in <head>."""
    tag = f"<style>{css}</style>"
    return html.replace("</head>", tag + "</head>", 1) if "</head>" in html else tag + html


def render_styles(browser, doc):
    page = browser.new_page()
    page.route("http://bench.local/doc", serve(doc, "text/html; charset=utf-8"))
    page.goto("http://bench.local/doc")
    page.wait_for_timeout(300)
    out = page.evaluate(STYLE_PROBE_JS)
    page.close()
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--version", default="0.23.9")
    args = ap.parse_args()
    OUT.mkdir(exist_ok=True)
    summary = {}
    with sync_playwright() as p:
        browser = p.chromium.launch()
        try:
            for name, path in INPUTS.items():
                orig = path.read_text(encoding="utf-8")
                for var, opts in VARIANTS.items():
                    page = browser.new_page(viewport={"width": 1440, "height": 900})
                    logs = []
                    page.on("console", lambda m, logs=logs: logs.append(f"{m.type}: {m.text}"[:300]))
                    page.on("pageerror", lambda e, logs=logs: logs.append(f"pageerror: {e}"[:300]))
                    host = HOST.format(v=args.version, extra=POSTCSS if "postcss" in var else "")
                    page.route("http://bench.local/", serve(host, "text/html"))
                    page.goto("http://bench.local/")
                    res = page.evaluate(INIT_JS, {"html": orig, "opts": opts})
                    tag = f"{name}-{var}"
                    (OUT / f"{tag}.getHtml.html").write_text(res["html"], encoding="utf-8")
                    (OUT / f"{tag}.getHtml-asDocument.html").write_text(res["htmlAsDoc"], encoding="utf-8")
                    (OUT / f"{tag}.getCss.css").write_text(res["css"], encoding="utf-8")
                    (OUT / f"{tag}.project.json").write_text(json.dumps(res["project"], ensure_ascii=False, indent=1), encoding="utf-8")
                    diff = difflib.unified_diff(elide(orig).splitlines(), elide(res["html"]).splitlines(),
                                                "original", "getHtml", lineterm="", n=1)
                    (OUT / f"{tag}.diff.txt").write_text("\n".join(diff), encoding="utf-8")
                    cmp = compare(orig, res)
                    rebuilt = rebuild(res["html"], res["css"])
                    (OUT / f"{tag}.rebuilt.html").write_text(rebuilt, encoding="utf-8")
                    cmp["computed_style"] = {"original": render_styles(browser, orig), "rebuilt": render_styles(browser, rebuilt)}
                    cmp["canvas"] = res["canvas"]
                    cmp["hasUndoAfterLoad"] = res["hasUndoAfterLoad"]
                    cmp["grapesjs_version"] = res["version"]
                    cmp["console"] = logs[:15]
                    summary[tag] = cmp
                    if name == "cardnews" and var == "preserve":
                        (OUT / "ui-defaults.json").write_text(json.dumps(res["ui"], ensure_ascii=False, indent=1), encoding="utf-8")
                        page.screenshot(path=str(HERE / "screenshot-loaded.png"))
                        sel = page.evaluate(UI_JS)
                        # double-click the selected h2 in the canvas to open the built-in RTE toolbar
                        frame = page.frame_locator("iframe.gjs-frame")
                        frame.locator("section.card h2").nth(1).dblclick()
                        page.wait_for_timeout(500)
                        sel["rteToolbarVisible"] = page.locator(".gjs-rte-toolbar").is_visible()
                        sel["rteToolbarTitles"] = page.eval_on_selector_all(
                            ".gjs-rte-toolbar .gjs-rte-action", "els => els.map(e => e.title)")
                        page.screenshot(path=str(HERE / "screenshot-selected-rte.png"))
                        page.keyboard.press("Escape")
                        page.evaluate("() => { editor.select(null); }")
                        # default "code" button: export-template command -> CodeMirror viewers
                        page.evaluate("() => { editor.runCommand('export-template'); }")
                        page.wait_for_timeout(500)
                        sel["codeViewerReadOnly"] = page.evaluate(
                            "() => [...document.querySelectorAll('.CodeMirror')].map(c => c.CodeMirror.getOption('readOnly'))")
                        page.screenshot(path=str(HERE / "screenshot-code-viewer.png"))
                        (OUT / "ui-selected.json").write_text(json.dumps(sel, ensure_ascii=False, indent=1), encoding="utf-8")
                        # separate probe (an edit, outside the no-edit round trip): type one character
                        # into the <li> whose [^1] the deck's own script turned into <sup> in the canvas
                        page.evaluate("() => { editor.stopCommand('export-template'); }")
                        li = frame.locator("li").first
                        li.click()
                        li.dblclick()
                        page.wait_for_timeout(300)
                        editing = page.evaluate("""() => { const s = editor.getSelected();
                          return {selected: s && s.get('tagName'), type: s && s.get('type'),
                                  editing: !!editor.getEditing()}; }""")
                        # put the caret at the end of the first <li> inside the canvas and type there
                        li.evaluate("""el => { const r = el.ownerDocument.createRange(); r.selectNodeContents(el);
                          r.collapse(false); const s = el.ownerDocument.getSelection(); s.removeAllRanges(); s.addRange(r); }""")
                        page.keyboard.type("!")
                        editing["li_dom_after_typing"] = li.evaluate("el => el.innerHTML")
                        page.evaluate("() => { editor.select(null); }")
                        page.wait_for_timeout(300)
                        after = page.evaluate("() => editor.getHtml()")
                        (OUT / "edit-probe.getHtml.html").write_text(after, encoding="utf-8")
                        li_html = re.search(r"<ul>.*?</ul>", after, re.S)
                        probe = {"after_dblclick": editing, "li_after_edit": li_html.group(0) if li_html else None,
                                 "marker_[^1]_left": after.count("[^1]"), "sup_in_export": after.count("<sup"),
                                 "undo_steps": page.evaluate("() => editor.UndoManager.getStack().length")}
                        # control: the same steps on an <h2> the deck's script does not touch
                        h2 = frame.locator("section.card h2").nth(2)
                        h2.click()
                        h2.dblclick()
                        page.wait_for_timeout(300)
                        h2.evaluate("""el => { const r = el.ownerDocument.createRange(); r.selectNodeContents(el);
                          r.collapse(false); const s = el.ownerDocument.getSelection(); s.removeAllRanges(); s.addRange(r); }""")
                        page.keyboard.type("!")
                        page.evaluate("() => { editor.select(null); }")
                        page.wait_for_timeout(300)
                        after2 = page.evaluate("() => editor.getHtml()")
                        (OUT / "edit-probe-2.getHtml.html").write_text(after2, encoding="utf-8")
                        h2_html = re.search(r"<h2[^>]*>석 달 연속.*?</h2>", after2, re.S)
                        probe["control_h2_after_edit"] = h2_html.group(0) if h2_html else None
                        probe["control_li_still"] = re.search(r"<ul>.*?</ul>", after2, re.S).group(0)
                        (OUT / "edit-probe.json").write_text(json.dumps(probe, ensure_ascii=False, indent=1), encoding="utf-8")
                    page.close()
        finally:
            browser.close()
    (OUT / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1), encoding="utf-8")
    for tag, c in summary.items():
        print(f"== {tag} (grapesjs {c['grapesjs_version']})")
        for k in ("bytes_identical", "bytes", "doctype_in_getHtml", "head_in_getHtml", "title_kept_in_getHtml",
                  "meta_tags", "scripts", "comments", "marker_[^1]", "elements", "whitespace", "canvas", "css",
                  "computed_style"):
            print(f"  {k}: {json.dumps(c[k], ensure_ascii=False)}")
        print(f"  data_uris all kept: {c['data_uris']['all_kept_somewhere']}  html={c['data_uris']['in_getHtml']} css={c['data_uris']['in_getCss']}")
        print(f"  attributes: { {k: v for k, v in c['attributes'].items() if k != 'examples'} }")


if __name__ == "__main__":
    main()
