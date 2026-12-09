"""The copy of the document shown in the preview frame.

The frame is served with a CSP `sandbox` (and the editor's <iframe> has the sandbox attribute too): the document
runs as an origin of its own, so its scripts cannot read the editor's page, cookies or storage, and the editor's
API refuses its requests (they carry `Origin: null`). It may still load what it loads when opened from disk
(fonts and scripts from CDNs), so the preview looks like the file.

What is added to the copy, and only to it:
  * position markers on fragments and elements (htmldoc.stamp), so a click maps back to the source;
  * at the start of <head>: a hook that collects script errors and files that failed to load, and a stand-in for
    localStorage (an opaque origin has none): it starts from what the page saved before the last redraw, so a deck
    that remembers its view mode keeps it;
  * at the end of <body>: the setup for the bridge script and the bridge itself (static/frame.js).
"""

import json
import re
from pathlib import Path

from html_ppt_editor import htmldoc

FRAME_CSP = "sandbox allow-scripts allow-popups allow-modals; frame-ancestors 'self'; base-uri 'self'; form-action 'none'"
STATIC = Path(__file__).parent / "static"

_HEAD = re.compile(r"<head\b[^>]*>", re.I)
_BODY_END = re.compile(r"</body\s*>", re.I)

HOOK = """<script data-hpe>(function(){
if(/[?&]mode=edit(&|$)/.test(location.search)){
 /* 편집: until the preview has loaded (pictures included: the layout is then the one the person sees), a click is kept
    and the bridge acts on it then; the press does not take the keyboard from the page, which keeps what is typed */
 window.__HPE_EARLY__=null;
 addEventListener('mousedown',function(e){if(window.__HPE_READY__)return;e.preventDefault();e.stopPropagation();
  try{parent.postMessage({hpe:1,kind:'early-click'},'*');}catch(err){}},true);
 addEventListener('click',function(e){if(window.__HPE_READY__)return;
  window.__HPE_EARLY__={x:e.clientX,y:e.clientY};e.preventDefault();e.stopPropagation();},true);
}
var E=window.__HPE_ERRORS__=[],F=window.__HPE_FAILED__=[];
addEventListener('error',function(e){var t=e.target;
 if(t&&t!==window&&t.tagName){var u=t.currentSrc||t.src||t.href||'';if(u&&F.indexOf(u)<0&&F.length<20)F.push(String(u).slice(0,300));}
 else if(E.length<10)E.push(String(e.message||'오류').slice(0,200)+(e.lineno?' ('+e.lineno+'번째 줄)':''));
 if(window.__HPE_TELL__)window.__HPE_TELL__();},true);
addEventListener('unhandledrejection',function(e){if(E.length<10)E.push('Promise: '+String(e.reason&&e.reason.message||e.reason).slice(0,200));if(window.__HPE_TELL__)window.__HPE_TELL__();});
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


def frame_html(doc_id: str, src: str, version: int, view: dict | None) -> str:
    stamped, frag_src, elems = htmldoc.stamp(src)
    storage = (view or {}).get("storage") or {}
    if not isinstance(storage, dict):
        storage = {}
    setup = {
        "doc": doc_id,
        "v": version,
        "frags": frag_src,
        "elems": [{"key": e.key, "tag": e.tag} for e in elems],
        "fonts": htmldoc.document_fonts(src),  # the typefaces the toolbar offers (the document's own)
        # the slides/cards (the outline's units), as element markers in order: measured for overflow
        "units": [k for u in htmldoc.units(src) for k, e in enumerate(elems) if e.node == u.node],
        "scroll": (view or {}).get("scroll") or {},
    }
    hook = HOOK.replace("__SEED__", _script_safe(json.dumps(storage, ensure_ascii=False)))
    tail = (
        f"<script data-hpe>window.__HPE__={_script_safe(json.dumps(setup, ensure_ascii=False))};</script>\n"
        f"<script data-hpe>\n{_script_safe((STATIC / 'frame.js').read_text(encoding='utf-8'))}\n</script>\n"
    )
    head = _HEAD.search(stamped)
    stamped = stamped[: head.end()] + hook + stamped[head.end() :] if head else hook + stamped
    ends = list(_BODY_END.finditer(stamped))
    at = ends[-1].start() if ends else len(stamped)
    return stamped[:at] + tail + stamped[at:]
