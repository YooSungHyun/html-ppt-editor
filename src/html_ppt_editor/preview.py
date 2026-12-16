"""The copy of the document shown in the preview frame.

The frame is served with a CSP `sandbox` (and the editor's <iframe> has the sandbox attribute too): the document
runs as an origin of its own, so its scripts cannot read the editor's page, cookies or storage, and the editor's
API refuses its requests (they carry `Origin: null`). It may still load what it loads when opened from disk
(fonts and scripts from CDNs), so the preview looks like the file.

What is added to the copy, and only to it:
  * position markers on fragments and elements (htmldoc.stamp), so a click maps back to the source;
  * at the start of <head>: a hook that collects script errors and files that failed to load, a place for the bridge's
    listeners in front of the page's own (a page that stops every click or key would leave nothing to edit with), and
    a stand-in for localStorage (an opaque origin has none): it starts from what the page saved before the last
    redraw, so a deck that remembers its view mode keeps it;
  * at the end of <body>: the setup for the bridge script and the bridge itself (static/frame.js);
  * for a page that was packed in one file (bundle.py), what its loader would have done: see `_loaded`.

And one thing is turned off in it: a Content-Security-Policy the document sets itself in a <meta> (its http-equiv is
renamed). Such a policy would block the inline hook and bridge, and the preview would never be ready. The isolation
does not rest on it: the response's own CSP sandbox and the iframe's sandbox are what keep the document in its box.
The downloaded file keeps its meta as it is. A <meta> that reloads the page or sends it elsewhere (refresh) is turned
off the same way: the preview would leave the document.
"""

import base64
import json
import re
from pathlib import Path

from html_ppt_editor import bundle as bundles
from html_ppt_editor import htmldoc

FRAME_CSP = "sandbox allow-scripts allow-popups allow-modals; frame-ancestors 'self'; base-uri 'self'; form-action 'none'"
# a zip's other pages, shown in a frame of the document: the page around them is the sandboxed one, which is no 'self'
INNER_CSP = FRAME_CSP.replace(" frame-ancestors 'self';", "")
STATIC = Path(__file__).parent / "static"

_HEAD = re.compile(r"<head\b[^>]*>", re.I)
_BODY_END = re.compile(r"</body\s*>", re.I)
_CSP_META = re.compile(r"(<meta\b[^>]*?\s)http-equiv(\s*=\s*[\"']?\s*(?:content-security-policy|refresh)\b)", re.I)

HOOK = """<script data-hpe>(function(){
try{Object.defineProperty(window,'__HPE_P__',{value:window.parent});}catch(err){}
var E=window.__HPE_ERRORS__=[],F=window.__HPE_FAILED__=[];
addEventListener('error',function(e){var t=e.target;
 if(t&&t!==window&&t.tagName){var u=t.currentSrc||t.src||t.href||'';if(u&&F.indexOf(u)<0&&F.length<20)F.push(String(u).slice(0,300));}
 else if(E.length<10)E.push(String(e.message||'오류').slice(0,200)+(e.lineno?' ('+e.lineno+'번째 줄)':''));
 if(window.__HPE_TELL__)window.__HPE_TELL__();},true);
addEventListener('unhandledrejection',function(e){if(E.length<10)E.push('Promise: '+String(e.reason&&e.reason.message||e.reason).slice(0,200));if(window.__HPE_TELL__)window.__HPE_TELL__();});
var Q={w:{},d:{}};window.__HPE_ON__=function(at,type,fn){(Q[at][type]=Q[at][type]||[]).push(fn);};
['click','dblclick','auxclick','contextmenu','mousedown','mouseup','pointerdown','pointerup','touchstart','submit','keydown','keypress','keyup','beforeinput','input','paste','copy','cut','selectstart','dragstart'].forEach(function(type){
 addEventListener(type,function(e){var over=false;
  e.stopPropagation=function(){over=true;Event.prototype.stopImmediatePropagation.call(e);};
  (Q.w[type]||[]).forEach(function(f){f.call(window,e);});
  if(!over)(Q.d[type]||[]).forEach(function(f){f.call(document,e);});
  delete e.stopPropagation;},true);});
var seed=__SEED__,ok=true;try{window.localStorage.getItem('x');}catch(err){ok=false;}
if(!ok){var d={};Object.keys(seed).forEach(function(k){d[k]=String(seed[k]);});
 var s={getItem:function(k){k=String(k);return Object.prototype.hasOwnProperty.call(d,k)?d[k]:null;},
  setItem:function(k,v){d[String(k)]=String(v);if(window.__HPE_TELL__)window.__HPE_TELL__();},
  removeItem:function(k){delete d[String(k)];if(window.__HPE_TELL__)window.__HPE_TELL__();},
  clear:function(){d={};},key:function(i){return Object.keys(d)[i]||null;}};
 Object.defineProperty(s,'length',{get:function(){return Object.keys(d).length;}});
 window.__HPE_STORE__=function(){return d;};
 try{Object.defineProperty(window,'localStorage',{value:s,configurable:true});}catch(err){}
 try{Object.defineProperty(window,'sessionStorage',{value:s,configurable:true});}catch(err){}}
})();</script>"""


def _script_safe(text: str) -> str:
    return text.replace("</script", "<\\/script").replace("<!--", "<\\!--")


def _small_int(value) -> int:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 100000 else 0


_FONT = re.compile(r"font/|application/(?:x-)?font-|application/vnd\.ms-fontobject", re.I)
_LOADING_TAG = re.compile(r"<(?:script|link)\b[^>]*>", re.I)
_CHECKED = re.compile(r"""\s(?:integrity|crossorigin)(?:\s*=\s*(?:"[^"]*"|'[^']*'|[^\s"'>]+))?(?=[\s/>])""", re.I)


def _loaded(page: str, bundle: dict, parts: Path) -> tuple[str, str]:
    """(the page, what goes before its scripts) as the loader of its shell would have made them. Its files are asked
    for by uuid, next to the page, except the fonts: those are fetched with CORS, which a sandboxed page (and one
    behind a password) does not pass, so they are written in. For the same reason the tags that load scripts and
    styles lose their crossorigin and integrity."""

    def font(m: re.Match) -> str:
        mime = bundle["parts"].get(m[0], "")
        if not _FONT.match(mime):
            return m[0]
        return f"data:{mime};base64,{base64.b64encode((parts / m[0]).read_bytes()).decode('ascii')}"

    page = _LOADING_TAG.sub(lambda m: _CHECKED.sub("", m[0]), page)
    resources = _script_safe(json.dumps(bundle["resources"], ensure_ascii=False))
    return bundles.UUID.sub(font, page), f"<script data-hpe>window.__resources={resources};</script>"


def frame_html(
    doc_id: str, src: str, version: int, view: dict | None, bundle: dict | None = None, parts: Path | None = None
) -> str:
    """bundle, parts: what the document's record says of the files packed with it, and the folder they are in."""
    stamped, frag_src, elems = htmldoc.stamp(src)
    storage = (view or {}).get("storage") or {}
    if not isinstance(storage, dict):
        storage = {}
    at = {e.node: k for k, e in enumerate(elems)}
    setup = {
        "doc": doc_id,
        "v": version,
        "frags": frag_src,
        "elems": [{"key": e.key, "tag": e.tag} for e in elems],
        # loose text (htmldoc.runs), by the element it is directly in (its marker; -1: the body), in order
        "runs": [{"h": at.get(r.node, -1), "src": src[r.start : r.end]} for r in htmldoc.runs(src)],
        "inline": sorted(htmldoc.INLINE),
        "fonts": htmldoc.document_fonts(src),  # the typefaces the toolbar offers (the document's own)
        # the slides/cards (the outline's units), as element markers in order: measured for overflow
        "units": [k for u in htmldoc.units(src) for k, e in enumerate(elems) if e.node == u.node],
        "scroll": (view or {}).get("scroll") or {},
        # the slide the person was on, and how many of its parts were shown: a deck that shows one slide at a time
        # is turned back to it after a redraw
        "unit": _small_int((view or {}).get("unit")),
        "shown": _small_int((view or {}).get("shown")),
    }
    hook = HOOK.replace("__SEED__", _script_safe(json.dumps(storage, ensure_ascii=False)))
    tail = (
        f"<script data-hpe>window.__HPE__={_script_safe(json.dumps(setup, ensure_ascii=False))};</script>\n"
        f"<script data-hpe>\n{_script_safe((STATIC / 'frame.js').read_text(encoding='utf-8'))}\n</script>\n"
    )
    stamped = _CSP_META.sub(r"\1data-hpe-http-equiv\2", stamped)
    if bundle:
        stamped, resources = _loaded(stamped, bundle, parts)
        hook += resources
    head = _HEAD.search(stamped)
    stamped = stamped[: head.end()] + hook + stamped[head.end() :] if head else hook + stamped
    ends = list(_BODY_END.finditer(stamped))
    at = ends[-1].start() if ends else len(stamped)
    return stamped[:at] + tail + stamped[at:]
