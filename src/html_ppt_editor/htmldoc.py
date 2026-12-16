"""Pure functions on the source text of an uploaded HTML document. No files, no processes (except
`node --check` for script syntax, which is optional).

The source text is the document; what a browser shows is not. A page's scripts rewrite its DOM (wrap
slides, turn markers into links, draw charts), so saving the DOM of the preview would write all of that
back into the user's file. Instead (the backoffice card editor's rule): find each element's place in the
source, put position markers only into the copy that is shown in the preview (`stamp`), and when a person
edits a piece of text, write just that piece back into the source at that place (`patch_block`, and
`split_block` / `join_blocks` for Enter and Backspace between blocks).

  * `parse`            elements with their source positions (start tag, inner, end tag).
  * `fragments`        pieces of text a person can edit in place: an element whose content is text and
                       inline formatting only (a heading, a paragraph, a list item, a cell).
  * `elements`         elements a person can pick, move up/down, duplicate or delete (`apply_element`).
  * `stamp`            the preview copy: `data-hpe-t="n"` on fragments, `data-hpe-e="k"` on elements.
  * `patch_block`      write one typed block back by its element number; refuse when the source changed under
                       it. (`patch_fragment`, by fragment number, is the earlier form: the page no longer sends it.)
"""

import hashlib
import html
import re
import urllib.parse
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import lru_cache
from html.parser import HTMLParser

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr",
}  # fmt: skip
# Inline formatting a text fragment may contain (and keep).
INLINE = {
    "a", "abbr", "b", "bdi", "bdo", "br", "cite", "code", "data", "del", "dfn", "em", "font", "i", "img", "ins",
    "kbd", "mark", "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "time", "u", "var", "wbr",
}  # fmt: skip
# Nothing inside these is edited by hand or picked (their content is not shown as text, or not editable) — but for a
# drawing: an <svg>'s parts are picked, and its texts that hold only letters are typed (_drawn, _svg_text); and HTML
# laid out in a drawing (<foreignObject>: every slide of a Marp deck) is HTML like any other.
OPAQUE = {
    "script", "style", "template", "noscript", "textarea", "select", "option", "title", "head", "iframe",
    "canvas", "video", "audio", "object", "svg", "math", "input",
}  # fmt: skip
# ... of these, the ones seen on the page: picked, moved and deleted as a whole.
EMBEDDED = {"iframe", "canvas", "video", "audio", "object", "math", "select", "textarea", "input"}
HTML_IN_SVG = "foreignobject"
# Start tags that close an open element of the same group (the HTML rules for omitted end tags, the common ones).
_IMPLIED_CLOSE = {
    "p": {"p"}, "li": {"li"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "tr": {"tr", "td", "th"},
    "td": {"td", "th"}, "th": {"td", "th"}, "option": {"option"}, "thead": {"tbody", "tfoot", "tr", "td", "th"},
    "tbody": {"thead", "tbody", "tfoot", "tr", "td", "th"}, "tfoot": {"thead", "tbody", "tr", "td", "th"},
}  # fmt: skip
_BLOCK_STARTS = {
    "address", "article", "aside", "blockquote", "div", "dl", "fieldset", "figure", "footer", "form", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p", "pre", "section", "table", "ul",
}  # fmt: skip
# Text blocks that can be typed into even when empty (a new paragraph, an empty table cell or list item).
EMPTY_OK = {
    "p", "li", "h1", "h2", "h3", "h4", "h5", "h6", "td", "th", "dd", "dt", "blockquote", "figcaption",
}  # fmt: skip
HEADINGS = {"h1", "h2", "h3", "h4", "h5", "h6"}
_BLANK = re.compile(r"(?:\s|<br\s*/?>)*", re.I)
# One edit reads its source several times over (find the element, check it, number what comes after), and the redraw
# that follows reads the new source again: what is read from a source — its elements, its folded view — is kept for
# the last few sources. On a 5 MB deck that is most of the time a typing save and its redraw take. What is kept is
# shared between callers: it is read, never changed.
KEPT_SOURCES = 4
TEXT_STAMP = "data-hpe-t"
ELEMENT_STAMP = "data-hpe-e"
_STAMPS = re.compile(r' data-hpe-[te]="\d+"')


class DocError(Exception):
    """A failure that can be shown to the person (one line on what did not work)."""


class EditError(DocError):
    """Claude's edit batch was refused: nothing was changed (the message says why, for Claude to retry)."""


class StaleError(DocError):
    """The preview showed an older version of that place: the document changed under it."""


@dataclass
class Node:
    tag: str
    start: int  # index of '<' of the start tag
    open_end: int  # index just after '>' of the start tag
    parent: int | None
    close_start: int | None = None  # index of '</' of the end tag (None: void, or never closed)
    end: int | None = None  # index just after the end tag (void: = open_end)
    children: list[int] = field(default_factory=list)
    text: bool = False  # has non-blank text directly inside
    opaque: bool = False  # inside (or is) an OPAQUE element

    @property
    def closed(self) -> bool:
        return self.end is not None


class _Tree(HTMLParser):
    def __init__(self, src: str):
        super().__init__(convert_charrefs=False)
        self.src = src
        self.lines = [0]
        for m in re.finditer("\n", src):
            self.lines.append(m.end())
        self.nodes: list[Node] = []
        self.stack: list[int] = []
        self.feed(src)
        self.close()  # what is still on the stack was never closed: its end stays None

    def _at(self) -> int:
        line, col = self.getpos()
        return self.lines[line - 1] + col

    def _open(self, tag: str, raw: str, void: bool) -> None:
        at = self._at()
        closes = _IMPLIED_CLOSE.get(tag, ())  # <li> closes an open <li> of the same list, and so on
        while self.stack and self.nodes[self.stack[-1]].tag in closes:
            self._close_top(at)
        if tag in _BLOCK_STARTS and self.stack and self.nodes[self.stack[-1]].tag == "p":
            self._close_top(at)  # a block start closes an open <p>
        parent = self.stack[-1] if self.stack else None
        pnode = self.nodes[parent] if parent is not None else None
        node = Node(
            tag=tag,
            start=at,
            open_end=at + len(raw),
            parent=parent,
            opaque=bool(pnode and pnode.opaque and pnode.tag != HTML_IN_SVG) or tag in OPAQUE,
        )
        self.nodes.append(node)
        index = len(self.nodes) - 1
        if pnode is not None:
            pnode.children.append(index)
        if void:
            node.end = node.open_end
        else:
            self.stack.append(index)

    def _close_top(self, at: int) -> None:
        """An element closed by implication: it ends where the next thing starts (no end tag of its own)."""
        index = self.stack.pop()
        self.nodes[index].close_start = at
        self.nodes[index].end = at

    def handle_starttag(self, tag, attrs):
        raw = self.get_starttag_text() or ""
        self._open(tag, raw, tag in VOID)

    def handle_startendtag(self, tag, attrs):
        raw = self.get_starttag_text() or ""
        self._open(tag, raw, True)

    def handle_endtag(self, tag):
        at = self._at()
        if tag in VOID:
            return
        if tag not in (self.nodes[i].tag for i in self.stack):
            return  # a stray end tag: ignore it
        close = self.src.find(">", at)
        end = (close + 1) if close >= 0 else len(self.src)
        while self.stack:
            index = self.stack.pop()
            node = self.nodes[index]
            if node.tag == tag:
                node.close_start, node.end = at, end
                return
            node.close_start = node.end = at  # closed by an outer end tag (an omitted end tag)

    def handle_data(self, data):
        if self.stack and data.strip():
            self.nodes[self.stack[-1]].text = True

    def handle_entityref(self, name):
        if self.stack:
            self.nodes[self.stack[-1]].text = True

    handle_charref = handle_entityref


@lru_cache(maxsize=KEPT_SOURCES)
def parse(src: str) -> list[Node]:
    """The elements of the source, in source order. The list is kept and shared (KEPT_SOURCES): do not change it."""
    return _Tree(src).nodes


def _in_body(nodes: list[Node], node: Node) -> bool:
    i = node.parent
    while i is not None:
        if nodes[i].tag == "body":
            return True
        i = nodes[i].parent
    return node.tag != "html" and not any(n.tag == "body" for n in nodes)  # a fragment without <body>


# ── text fragments ───────────────────────────────────────────────────
@dataclass(frozen=True)
class Fragment:
    node: int  # index in parse()
    tag: str
    inner: int  # source index where the content starts
    inner_end: int  # source index where the content ends


def _all_inline(nodes: list[Node], i: int) -> bool:
    return all(
        nodes[c].tag in INLINE and nodes[c].closed and _all_inline(nodes, c) for c in nodes[i].children
    )


def _has_text(nodes: list[Node], i: int) -> bool:
    return nodes[i].text or any(_has_text(nodes, c) for c in nodes[i].children)


def fragments(src: str, nodes: list[Node] | None = None) -> list[Fragment]:
    """Editable text pieces in source order: the outermost elements whose content is text and inline formatting only.
    (Formatting in a run of loose text — see runs — belongs to that run.)"""
    nodes = nodes if nodes is not None else parse(src)
    loose = {i for r in _runs(src) for i in r.inline}
    ok = [
        n.closed
        and n.close_start is not None
        and not n.opaque
        and n.tag not in VOID
        and n.tag not in ("html", "body")
        and _in_body(nodes, n)
        and _all_inline(nodes, i)
        and (
            (n.close_start > n.open_end and _has_text(nodes, i))
            or (n.tag in EMPTY_OK and _BLANK.fullmatch(src[n.open_end : n.close_start]) is not None)
        )
        for i, n in enumerate(nodes)
    ]
    found = []
    for i, n in enumerate(nodes):
        if ok[i] and not (n.parent is not None and ok[n.parent]) and i not in loose:
            found.append(Fragment(i, n.tag, n.open_end, n.close_start))  # type: ignore[arg-type]
    return found


# ── loose text: beside other things in the same box ──────────────────
# A title with an icon in it, a list item with a list under it, "62<div>percent</div>": the box is no text block (it
# holds more than text), so its text is taken by the run: what stands between two such things, with the formatting in
# it. A run has no element of its own; it is named by its place in this list and its content.
@dataclass(frozen=True)
class Run:
    node: int  # the element it is directly in (index in parse())
    start: int
    end: int
    inline: tuple[int, ...]  # the formatting elements in it (indexes in parse(), outermost only)


_NO_TEXT_IN = {"html", "head", "table", "thead", "tbody", "tfoot", "tr", "colgroup"}  # (stray text there is moved out)
_NOT_TEXT = re.compile(r"<!--[\s\S]*?-->|<[!?/][^>]*>")  # comments, declarations, stray end tags: a run ends there


@lru_cache(maxsize=KEPT_SOURCES)
def _runs(src: str) -> tuple[Run, ...]:
    nodes = parse(src)
    found: list[Run] = []
    for i, n in enumerate(nodes):
        if not n.text or n.opaque or n.tag in _NO_TEXT_IN or not (n.tag == "body" or _in_body(nodes, n)):
            continue
        if n.tag != "body" and (n.close_start is None or _all_inline(nodes, i)):
            continue  # (never closed, or a text block — or formatting in one)
        pieces: list[tuple[int, int, int | None]] = []  # (start, end, formatting element or None for text)

        def close(node=i, pieces=pieces) -> None:
            if any(c is None and src[a:b].strip() for a, b, c in pieces):
                a, b = pieces[0][0], pieces[-1][1]
                whole = src[a:b]
                a, b = a + len(whole) - len(whole.lstrip()), b - len(whole) + len(whole.rstrip())
                found.append(Run(node, a, b, tuple(c for _, _, c in pieces if c is not None)))
            pieces.clear()

        at = n.open_end
        for c in n.children:
            child = nodes[c]
            _texts(src, at, child.start, pieces, close)
            if child.tag in INLINE and child.closed and _all_inline(nodes, c):
                pieces.append((child.start, child.end, c))  # type: ignore[arg-type]
            else:
                close()
            if child.end is None:
                break  # (never closed: where the text after it begins is not known)
            at = child.end
        else:
            _texts(src, at, n.close_start if n.close_start is not None else len(src), pieces, close)
        close()
    return tuple(sorted(found, key=lambda r: r.start))


def _texts(src: str, start: int, end: int, pieces: list, close: Callable[[], None]) -> None:
    """The text between two children, cut where a comment stands."""
    at = start
    for m in _NOT_TEXT.finditer(src, start, end):
        if m.start() > at:
            pieces.append((at, m.start(), None))
        close()
        at = m.end()
    if end > at:
        pieces.append((at, end, None))


def runs(src: str) -> list[Run]:
    return list(_runs(src))


def patch_run(src: str, n: int, old: str, new: str) -> tuple[str, str, "Written | None"]:
    """A person's typing in loose text n, if it still is what the preview showed (or only one is) → (the source, the
    run as written, where the element around it is now — None for text directly in <body>)."""
    found = runs(src)
    run = found[n] if 0 <= n < len(found) and src[found[n].start : found[n].end] == old else None
    if run is None:
        same = [r for r in found if src[r.start : r.end] == old]
        if len(same) != 1:
            raise StaleError("그 사이 문서가 바뀌었습니다 — 화면을 새로 그린 뒤 다시 고쳐 주세요.")
        run = same[0]
    cleaned = clean_fragment(new, old, set(document_fonts(src)))
    if _canon(cleaned) == _canon(old):
        cleaned = old
    out = src[: run.start] + cleaned + src[run.end :]
    before = elements(src)
    host = parse(src)[run.node]
    if not any(e.node == run.node for e in before):
        return out, cleaned, None
    return out, cleaned, _written(out, host.start, before, host.end)  # type: ignore[arg-type]


# ── elements a person can pick and move ──────────────────────────────
@dataclass(frozen=True)
class Element:
    node: int
    tag: str
    start: int
    end: int
    key: str  # fingerprint of the element's source: the preview must have seen this very element


def _key(outer: str) -> str:
    return hashlib.sha1(outer.encode("utf-8")).hexdigest()[:12]


def _drawn(nodes: list[Node], i: int) -> bool:
    """Element i is an <svg> drawn in the page, or a part of one (a shape, a text, a group): not inside a script,
    style, title … of it, nor inside any other element whose content is not shown as it is written."""
    n: Node | None = nodes[i]
    seen_svg = False
    while n is not None and n.opaque:
        if n.tag != "svg" and n.tag in OPAQUE:
            return False
        seen_svg = seen_svg or n.tag == "svg"
        n = nodes[n.parent] if n.parent is not None else None
    return seen_svg


def _svg_part(nodes: list[Node], i: int) -> bool:
    """Element i is inside an <svg> drawn in the page (a shape, a text, a group of them), not the <svg> itself."""
    parent = nodes[i].parent
    return parent is not None and nodes[parent].opaque and _drawn(nodes, i)


def _embedded(nodes: list[Node], n: Node) -> bool:
    """A frame, a video, a canvas, a field … on the page itself (not something inside such a one)."""
    around = nodes[n.parent] if n.parent is not None else None
    return n.tag in EMBEDDED and not (around and around.opaque and around.tag != HTML_IN_SVG)


@lru_cache(maxsize=KEPT_SOURCES)
def _elements(src: str) -> tuple[Element, ...]:
    nodes = parse(src)
    found = []
    for i, n in enumerate(nodes):
        if n.end is None or n.tag in ("html", "head", "body", "br", "wbr") or not _in_body(nodes, n):
            continue
        if n.opaque and not _drawn(nodes, i) and not _embedded(nodes, n):
            continue
        found.append(Element(i, n.tag, n.start, n.end, _key(src[n.start : n.end])))
    return tuple(found)


def elements(src: str) -> list[Element]:
    """Elements inside <body> that can be picked: closed (or void), not inside script/style/... In source order.
    A drawing (<svg>) is picked as a whole, and so is each of its parts — a text, a shape, a group — as PowerPoint
    picks one shape of a drawing."""
    return list(_elements(src))


# ── the preview copy ─────────────────────────────────────────────────
def _insert_at(node: Node, src: str) -> int:
    """Where to put an attribute into a start tag: before '>' or before '/>'."""
    end = node.open_end - 1
    if end > node.start and src[end - 1] == "/":
        end -= 1
    return end


def stamp(src: str) -> tuple[str, list[str], list[Element]]:
    """The copy shown in the preview, with position markers; the source of every fragment (in marker order);
    the pickable elements (in marker order). The markers never reach the document or a download."""
    nodes = parse(src)
    frags = fragments(src, nodes)
    elems = elements(src)
    marks: dict[int, str] = {}
    for n, f in enumerate(frags):
        at = _insert_at(nodes[f.node], src)
        marks[at] = marks.get(at, "") + f' {TEXT_STAMP}="{n}"'
    for k, e in enumerate(elems):
        at = _insert_at(nodes[e.node], src)
        marks[at] = marks.get(at, "") + f' {ELEMENT_STAMP}="{k}"'
    out, last = [], 0
    for at in sorted(marks):
        out.append(src[last:at])
        out.append(marks[at])
        last = at
    out.append(src[last:])
    return "".join(out), [src[f.inner : f.inner_end] for f in frags], elems


def unstamp(stamped: str) -> str:
    return _STAMPS.sub("", stamped)


# ── writing an edited fragment back ──────────────────────────────────
# What a person may put into a fragment by hand: formatting tags (no attributes), <br>, any start tag that was
# already in that fragment (kept byte for byte: a link, a styled span, a picture), and what the toolbar makes (a
# <span> with plain styles, an <a> to a safe address — clean_fragment). Everything else becomes text.
_FORMAT = {
    "b": "b",
    "strong": "strong",
    "i": "i",
    "em": "em",
    "u": "u",
    "s": "s",
    "strike": "s",
    "sub": "sub",
    "sup": "sup",
}
_LINE_BREAKS = {"div", "p"}  # what contenteditable inserts for a new line: written as <br>
FRAGMENT_MAX = 20000


class _Events(HTMLParser):
    """A fragment as a list of events: ("text", unescaped) / ("start", tag, raw start tag, attrs) / ("end", tag)."""

    def __init__(self, text: str):
        super().__init__(convert_charrefs=True)
        self.events: list[tuple] = []
        self.feed(text)
        self.close()

    def handle_starttag(self, tag, attrs):
        self.events.append(("start", tag, self.get_starttag_text() or f"<{tag}>", tuple(sorted(attrs))))

    handle_startendtag = handle_starttag

    def handle_endtag(self, tag):
        self.events.append(("end", tag))

    def handle_data(self, data):
        if self.events and self.events[-1][0] == "text":
            self.events[-1] = ("text", self.events[-1][1] + data)
        else:
            self.events.append(("text", data))


def _canon(fragment: str) -> list[tuple]:
    """A comparable form: text with entities resolved and runs of white space as one space, tags by name."""
    out = []
    for e in _Events(fragment).events:
        if e[0] == "text":
            out.append(("text", re.sub(r"\s+", " ", e[1].replace("\xa0", " "))))
        elif e[0] == "start":
            out.append(("start", e[1], e[3]))
        else:
            out.append(e)
    return out


# Styles a person may add with the toolbar (on a <span>), and how their values must look.
_COLOR = re.compile(
    r"#[0-9a-fA-F]{3,8}|rgba?\(\s*[\d.]+%?\s*,\s*[\d.]+%?\s*,\s*[\d.]+%?\s*(?:,\s*[\d.]+%?\s*)?\)|[a-zA-Z]{3,20}"
)
_STYLE_VALUES = {
    "color": _COLOR,
    "background-color": _COLOR,
    "font-size": re.compile(
        r"\d{1,3}(?:\.\d{1,3})?(?:em|rem|%|px|pt)|(?:xx?-)?(?:small|large)|medium|smaller|larger"
    ),
    "font-weight": re.compile(r"bold|normal|bolder|lighter|[1-9]00"),
    "font-style": re.compile(r"italic|normal|oblique"),
    "text-decoration": re.compile(r"(?:(?:underline|line-through|overline|none)\s*){1,3}"),
    "text-decoration-line": re.compile(r"(?:(?:underline|line-through|overline|none)\s*){1,3}"),
    "font-family": re.compile(r"[\w\s,'\"가-힣-]{1,200}"),
}
_SAFE_HREF = re.compile(r"(?:https?:|mailto:|tel:|#|/|\./|\.\./|[^:/?#]*(?:[/?#]|$))", re.I)


def _rgb_hex(value: str) -> str:
    m = re.fullmatch(r"rgb\(\s*(\d+)\s*,\s*(\d+)\s*,\s*(\d+)\s*\)", value.strip())
    if not m or any(int(g) > 255 for g in m.groups()):
        return value
    return "#" + "".join(f"{int(g):02x}" for g in m.groups())


def _same_value(a: str | None, b: str | None) -> bool:
    """Two style values that mean the same (a browser re-spells #F37321 as rgb(243, 115, 33))."""
    if a is None or b is None:
        return a is b

    def norm(v: str) -> str:
        return re.sub(r"\s+", " ", _rgb_hex(v.strip().lower()))

    return norm(a) == norm(b)


def _declarations(style: str) -> list[tuple[str, str, int, int]]:
    """A style attribute's declarations: (property lower-cased, value, start, end) with end after its ';'."""
    out, depth, quote, start = [], 0, "", 0
    for i, ch in enumerate(style + ";"):
        if quote:
            quote = "" if ch == quote else quote
        elif ch in "'\"":
            quote = ch
        elif ch == "(":
            depth += 1
        elif ch == ")":
            depth = max(0, depth - 1)
        elif ch == ";" and depth == 0:
            part = style[start:i]
            if ":" in part:
                prop, _, value = part.partition(":")
                out.append((prop.strip().lower(), value.strip(), start, min(i + 1, len(style))))
            start = i + 1
    return out


def clean_style(style: str, fonts: set[str] | None = None) -> dict[str, str]:
    """The declarations of a toolbar style that may be written: known properties with plain values only."""
    kept: dict[str, str] = {}
    for prop, value, _, _ in _declarations(style):
        pattern = _STYLE_VALUES.get(prop)
        value = re.sub(r"\s*!important$", "", value)
        if not pattern or not pattern.fullmatch(value) or re.search(r"[;<>\\]|url|expression", value, re.I):
            continue
        if prop == "font-family":
            first = value.split(",")[0].strip().strip("'\"").lower()
            if first not in {f.lower() for f in (fonts or ())}:
                continue  # a typeface the document does not have would look different in the downloaded file
        if prop in ("color", "background-color"):
            value = _rgb_hex(value)
        kept[prop] = value
    return kept


def safe_href(href: str) -> str | None:
    """A link address a person may write: web, mail, phone, a place in the page, or a relative path."""
    href = href.strip()
    if not href or len(href) > 2000 or re.search(r"[\x00-\x20<>\"']", href) or not _SAFE_HREF.match(href):
        return None
    return href


# ── attributes of a start tag ────────────────────────────────────────
_ATTR = re.compile(r"""(\s+)([^\s"'>/=]+)(?:(\s*=\s*)("[^"]*"|'[^']*'|[^\s"'=<>`]+))?""")


def _attr_spans(start_tag: str) -> list[tuple[str, str | None, int, int]]:
    """(name lower-cased, raw value without quotes or None, start, end) of each attribute, the leading space included."""
    m = re.match(r"<[^\s/>]+", start_tag)
    pos = m.end() if m else 0
    out = []
    while True:
        a = _ATTR.match(start_tag, pos)
        if not a:
            return out
        value = a.group(4)
        if value is not None and value[:1] in "'\"":
            value = value[1:-1]
        out.append((a.group(2).lower(), value, a.start(), a.end()))
        pos = a.end()


def _tag_end(start_tag: str) -> int:
    """Where a new attribute goes: before '>' or '/>'."""
    end = len(start_tag) - 1
    if start_tag.endswith("/>"):
        end -= 1
        while end > 0 and start_tag[end - 1] in " \t\r\n":
            end -= 1
    return end


def _quoted(value: str) -> str:
    """A value as it is written between double quotes: only what must be escaped there is (an apostrophe stays — a
    style's 'Noto Sans KR' is not re-spelled when another declaration of that style changes)."""
    return html.escape(value, quote=False).replace('"', "&quot;")


def _attr(start_tag: str, name: str) -> str | None:
    """The value of attribute name (lower case) of a start tag, entities resolved; None when it is not there. Read
    the way the tag is parsed everywhere else here: any case, quoted or not, never from inside another value."""
    return next((html.unescape(v or "") for a, v, _, _ in _attr_spans(start_tag) if a == name), None)


def set_attr(start_tag: str, name: str, value: str | None) -> str:
    """The start tag with attribute name set to value (escaped, in double quotes), or removed (None). The other
    attributes stay as they were spelled."""
    for attr, _, a, b in _attr_spans(start_tag):
        if attr == name:
            if value is None:
                return start_tag[:a] + start_tag[b:]
            return start_tag[:a] + f' {name}="{_quoted(value)}"' + start_tag[b:]
    if value is None:
        return start_tag
    at = _tag_end(start_tag)
    return start_tag[:at] + f' {name}="{_quoted(value)}"' + start_tag[at:]


def set_style(start_tag: str, changes: dict[str, str | None]) -> str:
    """The start tag with single style declarations set or removed (None); every other declaration is kept byte for
    byte. An attribute left empty is removed."""
    raw = None
    for attr, value, _, _ in _attr_spans(start_tag):
        if attr == "style":
            raw = value or ""
    style = html.unescape(raw) if raw is not None else ""
    for prop, value in changes.items():
        found = [d for d in _declarations(style) if d[0] == prop]
        if found:
            _, _, a, b = found[-1]
            if value is None:
                if not style[a:b].rstrip().endswith(";"):
                    a = len(style[:a].rstrip().rstrip(";"))
                style = style[:a] + style[b:]
            else:
                lead = re.match(r"\s*", style[a:b]).group(0)  # type: ignore[union-attr]
                tail = ";" if style[a:b].rstrip().endswith(";") else ""
                style = style[:a] + f"{lead}{prop}: {value}{tail}" + style[b:]
        elif value is not None:
            # appended the way the attribute already ends: "a: 1; b: 2" or "a: 1; b: 2;" (so removing it again gives
            # back exactly what was there)
            body = style.rstrip()
            if not body:
                style = f"{prop}: {value}"
            elif body.endswith(";"):
                style = body + f" {prop}: {value};"
            else:
                style = body + f"; {prop}: {value}"
    style = style.strip()
    if style == (html.unescape(raw).strip() if raw is not None else ""):
        return start_tag
    return set_attr(start_tag, "style", style or None)


def _style_text(props: dict[str, str]) -> str:
    return "; ".join(f"{k}: {v}" for k, v in props.items())


def _unmarked(event: tuple) -> tuple:
    """A start event without the preview's marks: data-hpe-* attributes, hpe-* classes, a class left empty."""
    attrs = []
    for name, value in event[3]:
        if name.startswith("data-hpe"):
            continue
        if name == "class":
            value = " ".join(c for c in (value or "").split() if not c.startswith("hpe-"))
            if not value:
                continue
        attrs.append((name, value))
    return (*event[:3], tuple(attrs))


def clean_fragment(new: str, old: str, fonts: set[str] | None = None) -> str:
    """The edited fragment, reduced to what a person may write by hand: formatting tags, <br>, start tags that were
    already in the fragment (kept as spelled), and what the toolbar makes — a <span> with plain colour, size, typeface
    and emphasis styles, and an <a> to a safe address. Everything else becomes text (its content is kept)."""
    if len(new) > FRAGMENT_MAX:
        raise DocError(f"고친 글이 너무 깁니다({FRAGMENT_MAX}자 이하).")
    # start tags already in the fragment, by name and attributes (a browser may re-quote or re-escape them):
    # written back as they were spelled in the source. The preview's own marks on an element inside (its number, the
    # frame of a picked element: data-hpe-*, class hpe-*, a class left empty when that was taken off) are not the
    # document's and do not make a tag another one.
    old_events = [_unmarked(e) for e in _Events(old).events if e[0] == "start"]
    kept = {(e[1], e[3]): e[2] for e in old_events}
    # the same tags with their style or address changed by the toolbar: found by their other attributes
    similar = {
        (e[1], tuple(a for a in e[3] if a[0] not in ("style", "href"))): (e[2], dict(e[3]))
        for e in old_events
    }
    out: list[str] = []
    br = kept.get(("br", ()), "<br>")
    stack: list[tuple[str, str | None]] = []  # (tag as parsed, tag written or None when dropped)

    def start_tag(tag: str, attrs: tuple) -> str | None:
        raw = kept.get((tag, attrs))
        if raw is not None and tag not in OPAQUE:
            return raw
        given = dict(attrs)
        near = similar.get((tag, tuple(a for a in attrs if a[0] not in ("style", "href"))))
        if near and tag not in OPAQUE:
            raw, was = near
            if given.get("href") != was.get("href"):
                href = safe_href(given.get("href") or "")
                if href is None:
                    return raw
                raw = set_attr(raw, "href", href)
            before = clean_style(was.get("style") or "", fonts)
            after = clean_style(given.get("style") or "", fonts)
            changes: dict[str, str | None] = {
                k: v for k, v in after.items() if not _same_value(before.get(k), v)
            }
            changes.update({k: None for k in before if k not in after})
            return set_style(raw, changes) if changes else raw
        if tag == "span" and set(given) <= {"style"}:
            props = clean_style(given.get("style") or "", fonts)
            return f'<span style="{_quoted(_style_text(props))}">' if props else None
        # what the browser's colour / size / typeface commands make: written as a <span style>
        if tag == "font":
            parts = [f"color: {given['color']}"] if given.get("color") else []
            if given.get("face"):
                parts.append(f"font-family: {given['face']}")
            props = clean_style("; ".join([*parts, given.get("style") or ""]), fonts)
            return f'<span style="{_quoted(_style_text(props))}">' if props else None
        if tag == "a" and set(given) <= {"href"}:
            href = safe_href(given.get("href") or "")
            return f'<a href="{_quoted(href)}">' if href else None
        if tag in _FORMAT and not given:
            return f"<{_FORMAT[tag]}>"
        return None

    # characters the fragment spelled as entities (&nbsp; &copy; &#8203; …) keep that spelling; a no-break space is
    # written as &nbsp; unless the source had it as a bare character
    spelled: dict[str, str] = {}
    for ent in re.findall(r"&(?:#\d+|#[xX][0-9a-fA-F]+|[a-zA-Z][a-zA-Z0-9]*);", old):
        ch = html.unescape(ent)
        if len(ch) == 1 and ch not in "&<>":
            spelled.setdefault(ch, ent)
    if "\xa0" not in old:
        spelled.setdefault("\xa0", "&nbsp;")

    table = str.maketrans({"&": "&amp;", "<": "&lt;", ">": "&gt;", **spelled})

    def text_out(t: str) -> str:
        return t.translate(table)

    for e in _Events(new).events:
        if e[0] == "text":
            out.append(text_out(e[1]))
        elif e[0] == "start":
            e = _unmarked(e)
            tag = e[1]
            if tag == "br":
                out.append(kept.get(("br", e[3]), br))
                continue
            written = start_tag(tag, e[3])
            if written is None and tag in _LINE_BREAKS:
                if out:
                    out.append(br)
                continue
            if written is not None:
                out.append(written)
            if tag not in VOID:
                name = re.match(r"<([A-Za-z][\w-]*)", written) if written is not None else None
                # closed by the name it was written as
                stack.append((tag, name.group(1).lower() if name else None))
        else:
            tag = e[1]
            if any(t == tag for t, _ in stack):
                while stack:  # close what was opened inside it as well
                    t, w = stack.pop()
                    if w:
                        out.append(f"</{w}>")
                    if t == tag:
                        break
    while stack:
        t, w = stack.pop()
        if w:
            out.append(f"</{w}>")
    text = "".join(out)
    while text.endswith(br) and not old.rstrip().endswith(("<br>", "<br/>", "<br />")):
        text = text[: -len(br)]  # a trailing line break the editor added on its own
    return text


def locate(src: str, n: int, old: str) -> Fragment:
    """Fragment n of the source, if it still holds exactly what the preview showed (old)."""
    frags = fragments(src)
    if 0 <= n < len(frags) and src[frags[n].inner : frags[n].inner_end] == old:
        return frags[n]
    # the document changed meanwhile (Claude added or removed something before it): the piece is still found if
    # exactly one fragment holds exactly what the preview showed
    same = [f for f in frags if src[f.inner : f.inner_end] == old]
    if len(same) == 1:
        return same[0]
    raise StaleError("그 사이 문서가 바뀌었습니다 — 화면을 새로 그린 뒤 다시 고쳐 주세요.")


def patch_fragment(src: str, n: int, old: str, new: str) -> str:
    """Write a person's edit of fragment n back into the source. The source outside that fragment stays byte for byte.
    An edit that changes nothing (the same text and tags, spelled differently by the browser) leaves the source as it is."""
    f = locate(src, n, old)
    cleaned = clean_fragment(new, old)
    if _canon(cleaned) == _canon(old):
        return src
    return src[: f.inner] + cleaned + src[f.inner_end :]


# ── typing a block, by its element number (the frame keeps typing while its saves go out) ──
SPLIT_TAGS = {"p", "li", "div", "blockquote", "dd", "dt", "figcaption"} | HEADINGS
RETAG = {"p"} | HEADINGS
ALIGN = {"left", "center", "right", "justify"}
_FONT_FACE = re.compile(r"@font-face\s*\{[^}]*?font-family\s*:\s*([^;}]+)", re.I)
_GOOGLE_FONTS = re.compile(r"fonts\.googleapis\.com/css2?\?([^\"'\s)>]+)", re.I)
_FONT_FAMILY = re.compile(r"font-family\s*:\s*([^;}{<>]+)", re.I)
_GENERIC_FONTS = {
    "serif", "sans-serif", "monospace", "cursive", "fantasy", "system-ui", "emoji", "math", "fangsong", "inherit",
    "initial", "unset", "revert", "-apple-system", "blinkmacsystemfont", "ui-sans-serif", "ui-serif", "ui-monospace",
    "ui-rounded",
}  # fmt: skip


def document_fonts(src: str) -> list[str]:
    """Typefaces the document has: the ones it brings (@font-face, Google Fonts links), then the ones its CSS names.
    These are the ones a person may pick: the downloaded file uses them already."""
    # read from the folded view: a typeface's own data: blob (megabytes inside an @font-face) says nothing here, and
    # looking through it for the family name was most of the time a redraw of a big deck took
    return list(_fonts(fold(src).view))


@lru_cache(maxsize=KEPT_SOURCES)
def _fonts(src: str) -> tuple[str, ...]:
    found: list[str] = []
    for m in _FONT_FACE.finditer(src):
        found.append(m.group(1).strip().strip("'\"").strip())
    for m in _GOOGLE_FONTS.finditer(src):
        for part in html.unescape(m.group(1)).split("&"):
            if part.startswith("family="):
                name = urllib.parse.unquote_plus(part[len("family=") :]).split(":")[0]
                found.extend(n.strip() for n in name.split("|"))
    for m in _FONT_FAMILY.finditer(src):
        for name in m.group(1).split(","):
            name = html.unescape(name).strip().strip("'\"").strip()
            if name and "(" not in name and name.lower() not in _GENERIC_FONTS and not name.startswith("var"):
                found.append(name)
    out: list[str] = []
    for name in found:
        if name and len(name) <= 60 and name.lower() not in {o.lower() for o in out}:
            out.append(name)
    return tuple(out[:30])


@dataclass(frozen=True)
class Written:
    """Where a saved block is now: its element number and fingerprint, its content as written; how the numbers of
    the elements after it moved (elements numbered `shift_from` and later in the version before moved by `shift`); and
    the elements inside it now, in source order (number, fingerprint, tag): the preview picks them one by one; and the
    elements around it, innermost first (number, fingerprint, tag): their source changed with it, so their fingerprints
    did too."""

    k: int
    key: str
    src: str
    shift_from: int
    shift: int
    inner: tuple[tuple[int, str, str], ...] = ()
    outer: tuple[tuple[int, str, str], ...] = ()


# The texts of a drawing (<svg>) that can be typed into: one with nothing but letters in it.
SVG_TEXT = {"text", "tspan", "textpath"}


def _svg_text(nodes: list[Node], i: int) -> bool:
    n = nodes[i]
    return n.tag in SVG_TEXT and not n.children and n.close_start is not None and _svg_part(nodes, i)


def _text_block(nodes: list[Node], e: Element) -> Node:
    node = nodes[e.node]
    if _svg_text(nodes, e.node):
        return node
    if node.opaque or node.tag in VOID or node.close_start is None or not _all_inline(nodes, e.node):
        raise DocError("이 요소는 글로 고칠 수 없습니다 — 안에 글 말고 다른 덩어리가 있습니다.")
    return node


def _written(out: str, start: int, before: list[Element], old_end: int) -> Written:
    after = elements(out)
    k = next(i for i, e in enumerate(after) if e.start == start)
    node = parse(out)[after[k].node]
    inner = out[node.open_end : node.close_start] if node.close_start is not None else ""
    end = after[k].end
    inside = tuple((i, e.key, e.tag) for i, e in enumerate(after) if i > k and e.start < end)
    around = tuple((i, e.key, e.tag) for i, e in reversed(list(enumerate(after[:k]))) if e.end >= end)
    return Written(
        k,
        after[k].key,
        inner,
        sum(1 for e in before if e.start < old_end),
        len(after) - len(before),
        inside,
        around,
    )


def patch_block(
    src: str, k: int, key: str, new: str, align: str | None = None, tag: str | None = None
) -> tuple[str, Written]:
    """A person's typing in block k, written back: its content (cleaned as any hand edit), and with the toolbar its
    alignment (a single declaration of its style; '' removes it) and its paragraph style (h1–h6 / p: the tag name
    only). The source outside that block stays byte for byte."""
    before = elements(src)
    e = locate_element(src, k, key)
    nodes = parse(src)
    node = _text_block(nodes, e)
    old = src[node.open_end : node.close_start]
    cleaned = clean_fragment(new, old, set(document_fonts(src)))
    if _canon(cleaned) == _canon(old):
        cleaned = old
    if _svg_text(nodes, e.node) and (align is not None or tag or "<" in cleaned):
        raise DocError("그림(svg) 속 글에는 글자만 씁니다 — 꾸밈·정렬·문단 형식은 쓸 수 없습니다.")
    start_tag = src[node.start : node.open_end]
    end_tag = src[node.close_start : node.end]  # type: ignore[index]
    if align is not None:
        if align and align not in ALIGN:
            raise DocError("모르는 정렬입니다.")
        start_tag = set_style(start_tag, {"text-align": align or None})
    if tag and tag != node.tag:
        if tag not in RETAG or node.tag not in RETAG:
            raise DocError("이 덩어리의 문단 형식은 바꿀 수 없습니다(본문·제목만 서로 바꿉니다).")
        if not end_tag:
            raise DocError("끝 태그가 없는 덩어리는 문단 형식을 바꿀 수 없습니다.")
        start_tag = re.sub(r"^<[^\s/>]+", "<" + tag, start_tag)
        end_tag = f"</{tag}>"
    out = src[: node.start] + start_tag + cleaned + end_tag + src[node.end :]  # type: ignore[index]
    return out, _written(out, node.start, before, node.end)  # type: ignore[arg-type]


def split_block(
    src: str, k: int, key: str, head: str, tail: str, as_p: bool = False
) -> tuple[str, Written, Written]:
    """Enter in block k: its content becomes head and a new sibling right after it holds tail. The new block repeats
    the block's start tag without its id (at the end of a heading, as_p: a plain <p>), on a line of its own with the
    same indent when the block stands on its own line (and the file's own line break). A table cell is never split."""
    before = elements(src)
    e = locate_element(src, k, key)
    nodes = parse(src)
    node = _text_block(nodes, e)
    if node.tag not in SPLIT_TAGS:
        raise DocError("이 자리에서는 문단을 나눌 수 없습니다 — 줄 나누기(Shift+Enter)를 쓰세요.")
    old = src[node.open_end : node.close_start]
    fonts = set(document_fonts(src))
    head_c, tail_c = clean_fragment(head, old, fonts), clean_fragment(tail, old, fonts)
    if _canon(head_c) == _canon(old):
        head_c = old
    start_tag = src[node.start : node.open_end]
    end_tag = src[node.close_start : node.end]  # type: ignore[index]
    if as_p:
        if node.tag not in HEADINGS or _canon(tail_c) not in ([], [("text", " ")], [("text", "")]):
            raise DocError("제목 끝에서만 새 본문 문단으로 나눕니다.")
        new_start, new_end = "<p>", "</p>"
    else:
        new_start, new_end = set_attr(start_tag, "id", None), end_tag
    own = _own_line(src, node.start, node.end)  # type: ignore[arg-type]
    sep = (_newline(src) + src[own[0] : node.start]) if own else ""
    first = src[: node.start] + start_tag + head_c + end_tag
    out = first + sep + new_start + tail_c + new_end + src[node.end :]  # type: ignore[index]
    w_head = _written(out, node.start, before, node.end)  # type: ignore[arg-type]
    w_tail = _written(out, len(first) + len(sep), before, node.end)  # type: ignore[arg-type]
    return out, w_head, w_tail


def join_blocks(src: str, k: int, key: str, merged: str) -> tuple[str, Written]:
    """Backspace at the start of block k (or Delete at the end of the block before it): block k joins the text block
    right before it — merged is that block's content as the preview shows it now, with block k's at its end — and
    block k goes, with the blanks before it. Only between text blocks of the kinds Enter splits, with nothing but
    blanks between them (the opposite of a split)."""
    before = elements(src)
    e = locate_element(src, k, key)
    nodes = parse(src)
    node = _text_block(nodes, e)
    pool = nodes[node.parent].children if node.parent is not None else []
    at = pool.index(e.node) if e.node in pool else -1
    prev = nodes[pool[at - 1]] if at > 0 else None
    if (
        prev is None
        or prev.close_start is None
        or src[prev.end : node.start].strip()  # type: ignore[index]
        or prev.tag not in SPLIT_TAGS
        or node.tag not in SPLIT_TAGS
    ):
        raise DocError("앞에 이을 문단이 없습니다.")
    if prev.opaque or not _all_inline(nodes, pool[at - 1]):
        raise DocError("앞의 덩어리에는 글만 있는 것이 아니라 이을 수 없습니다.")
    old = src[prev.open_end : prev.close_start] + src[node.open_end : node.close_start]
    cleaned = clean_fragment(merged, old, set(document_fonts(src)))
    if _canon(cleaned) == _canon(old):
        cleaned = old
    out = src[: prev.open_end] + cleaned + src[prev.close_start : prev.end] + src[node.end :]  # type: ignore[index]
    return out, _written(out, prev.start, before, node.end)  # type: ignore[arg-type]


# ── properties of a picked element (Namo's 속성 dialog): only its start (and end) tag changes — and, for a
#    picture's link, the <a> around it ──
_LENGTH = re.compile(r"0|-?\d{1,4}(?:\.\d{1,3})?(?:em|rem|px|%)")
# the parts of a drawing that are painted (their colours: fill, stroke). Not a group: what is in it has colours of
# its own, which a colour given to the group does not change.
SVG_PAINTED = {
    "text",
    "tspan",
    "textpath",
    "rect",
    "circle",
    "ellipse",
    "path",
    "line",
    "polyline",
    "polygon",
}
# a place moved to by dragging (PowerPoint-like): an offset from where the element lies, in px, or added to an offset
# the document's own CSS already gives it (calc(50% + 12px))
_SHIFT = r"(?:-?\d{1,5}(?:\.\d{1,2})?px|calc\(-?\d{1,5}(?:\.\d{1,3})?(?:%|px|em|rem) [+-] \d{1,5}(?:\.\d{1,2})?px\))"
PROPS: dict[str, tuple[re.Pattern, set[str] | None, str]] = {
    # property: (allowed value, the tags it is for (None: any), what it is called)
    "text-align": (re.compile(r"left|center|right|justify"), None, "정렬"),
    "color": (_COLOR, None, "글자색"),
    "background-color": (_COLOR, None, "배경색"),
    "line-height": (re.compile(r"\d(?:\.\d{1,2})?|\d{1,3}(?:\.\d{1,2})?(?:em|px|%)"), None, "줄 간격"),
    "margin-top": (_LENGTH, None, "위 여백"),
    "margin-bottom": (_LENGTH, None, "아래 여백"),
    "width": (re.compile(_LENGTH.pattern + "|auto"), None, "너비"),
    "height": (re.compile(_LENGTH.pattern + "|auto"), None, "높이"),
    "min-height": (re.compile(_LENGTH.pattern + "|auto"), None, "최소 높이"),
    "translate": (re.compile(rf"none|{_SHIFT}(?: {_SHIFT})?"), None, "위치"),
    "fill": (_COLOR, SVG_PAINTED, "채움색"),
    "stroke": (_COLOR, SVG_PAINTED, "선 색"),
    "vertical-align": (re.compile(r"top|middle|bottom"), {"td", "th"}, "세로 정렬"),
}
LIST_TAGS = {"ul", "ol"}


def set_props(
    src: str,
    k: int,
    key: str,
    style: dict[str, str | None] | None = None,
    attrs: dict[str, str | None] | None = None,
    tag: str | None = None,
    link: str | None = None,
) -> tuple[str, str, int | None]:
    """Change properties of element k → (new source, what was done, its number now). style: single declarations set
    or removed (None), the others kept as spelled; attrs: a picture's alt, a link's href; tag: a list's kind (ul ↔ ol);
    link: a picture's link ('' takes it off). Values are checked; nothing else of the source changes."""
    e = locate_element(src, k, key)
    nodes = parse(src)
    node = nodes[e.node]
    start_tag = src[node.start : node.open_end]
    end_tag = src[node.close_start : node.end] if node.close_start is not None else ""  # type: ignore[index]
    said: list[str] = []
    changes: dict[str, str | None] = {}
    for prop, value in (style or {}).items():
        if prop not in PROPS:
            raise DocError(f"모르는 속성입니다: {prop}")
        pattern, tags, name = PROPS[prop]
        if tags is not None and e.tag not in tags:
            raise DocError(f"<{e.tag}> 에는 {name}을(를) 쓸 수 없습니다.")
        if value is not None:
            colour = prop in ("color", "background-color", "fill", "stroke")
            value = value.strip() if colour else value.strip().lower()
            if not pattern.fullmatch(value):
                raise DocError(f"{name} 값이 올바르지 않습니다: {value[:40]}")
            if colour:
                value = _rgb_hex(value)
        changes[prop] = value
        said.append(f"{name} {value if value is not None else '없앰'}")
    if changes:
        start_tag = set_style(start_tag, changes)
    for name, value in (attrs or {}).items():
        if name == "alt" and e.tag == "img":
            if value is not None and len(value) > 300:
                raise DocError("대체 글이 너무 깁니다(300자 이하).")
            start_tag = set_attr(start_tag, "alt", value)
            said.append("대체 글")
        elif name == "href" and e.tag == "a":
            href = safe_href(value or "")
            if href is None:
                raise DocError("쓸 수 없는 링크 주소입니다.")
            start_tag = set_attr(start_tag, "href", href)
            said.append(f"주소 {href[:60]}")
        else:
            raise DocError(f"<{e.tag}> 의 {name} 은(는) 여기서 바꿀 수 없습니다.")
    if tag and tag != e.tag:
        if tag not in LIST_TAGS or e.tag not in LIST_TAGS or not end_tag:
            raise DocError("목록의 종류(글머리 ↔ 번호)만 바꿀 수 있습니다.")
        start_tag = re.sub(r"^<[^\s/>]+", "<" + tag, start_tag)
        end_tag = f"</{tag}>"
        said.append("번호 목록" if tag == "ol" else "글머리 목록")
    edits: list[tuple[int, int, str]] = [(node.start, node.open_end, start_tag)]
    if end_tag:
        edits.append((node.close_start, node.end, end_tag))  # type: ignore[arg-type]
    if link is not None:
        if e.tag != "img":
            raise DocError("링크는 그림에만 여기서 겁니다 — 글에는 서식 도구 모음의 '링크'를 쓰세요.")
        parent = nodes[node.parent] if node.parent is not None else None
        alone = (
            parent is not None
            and parent.tag == "a"
            and parent.close_start is not None
            and not (src[parent.open_end : node.start] + src[node.end : parent.close_start]).strip()
        )
        href = safe_href(link) if link else None
        if link and href is None:
            raise DocError("쓸 수 없는 링크 주소입니다.")
        if alone and href:
            edits.append(
                (parent.start, parent.open_end, set_attr(src[parent.start : parent.open_end], "href", href))
            )
        elif alone:  # the link taken off: the <a> around the picture goes, the picture stays
            edits += [(parent.start, parent.open_end, ""), (parent.close_start, parent.end, "")]
            said.append("링크 없앰")
        elif href:
            edits += [(node.start, node.start, f'<a href="{_quoted(href)}">'), (node.end, node.end, "</a>")]
        if href:
            said.append(f"링크 {href[:60]}")
    out, where = _edit_all(src, edits)
    if out == src:
        return src, "", k
    did = f"<{e.tag}> 속성: " + ", ".join(said)
    return out, did, _index_at(out, where(node.start))


# ── element operations: up, down, duplicate, delete ──────────────────
ELEMENT_OPS = {"up": "위로 옮김", "down": "아래로 옮김", "dup": "하나 더 만듦", "del": "지움"}
_DATA_URI = re.compile(r"data:[\w/+.-]+;base64,[A-Za-z0-9+/=\s]{40,}")
_TAG = re.compile(r"<[^>]*>")
_INLINE_TAG = re.compile(
    r"</?(?:a|abbr|b|bdi|bdo|cite|code|data|del|dfn|em|font|i|ins|kbd|mark|q|s|samp|small|span|strike|strong|sub|sup|time|u|var)\b[^>]*>",
    re.I,
)
SNIPPET_MAX = 1500


def plain(fragment: str, limit: int = 60) -> str:
    """A piece of source as one short line of text: tags gone, entities resolved, <br> as ⏎, data: hidden."""
    text = re.sub(r"<br\s*/?>", " ⏎ ", fragment, flags=re.I)
    text = re.sub(r"<(script|style)\b[\s\S]*?</\1>", " ", text, flags=re.I)
    text = re.sub(r"<img\b[^>]*>", " [그림] ", text, flags=re.I)
    text = _INLINE_TAG.sub("", text)  # formatting tags do not split words
    text = " ".join(html.unescape(_TAG.sub(" ", text)).split())
    return text if len(text) <= limit else text[: limit - 1] + "…"


def line_of(src: str, index: int) -> int:
    return src.count("\n", 0, index) + 1


def locate_element(src: str, k: int, key: str) -> Element:
    """Element k of the source, if it is still the very element the preview showed (same fingerprint)."""
    elems = elements(src)
    if 0 <= k < len(elems) and elems[k].key == key:
        return elems[k]
    # something was added or removed before it meanwhile: it is still found if exactly one element is that very element
    same = [e for e in elems if e.key == key]
    if len(same) == 1:
        return same[0]
    raise StaleError("그 사이 문서가 바뀌었습니다 — 화면을 새로 그린 뒤 다시 골라 주세요.")


def describe_element(src: str, e: Element) -> dict:
    """What a picked element is, for the chat and for the history: its tag, its text, its source (short, data: hidden), its line."""
    outer = _DATA_URI.sub(lambda m: m.group(0).split(",")[0] + ",…", src[e.start : e.end])
    if len(outer) > SNIPPET_MAX:
        outer = outer[:SNIPPET_MAX] + f"…(이하 {len(outer) - SNIPPET_MAX}자 줄임)"
    return {
        "tag": e.tag,
        "text": plain(src[e.start : e.end]),
        "snippet": outer,
        "line": line_of(src, e.start),
        "lines": f"{line_of(src, e.start)}-{line_of(src, e.end)}",
    }


def _newline(src: str) -> str:
    """The line break a new line should use: CRLF in a file whose line breaks are all CRLF."""
    return "\r\n" if pure_crlf(src) else "\n"


def _own_line(src: str, start: int, end: int) -> tuple[int, int] | None:
    """If the element stands alone on its lines (only blanks before it and after it), the span of those whole lines."""
    line_start = src.rfind("\n", 0, start) + 1
    line_end = src.find("\n", end)
    line_end = len(src) if line_end < 0 else line_end + 1
    if src[line_start:start].strip() or src[end:line_end].strip():
        return None
    return line_start, line_end


def _siblings(nodes: list[Node], i: int) -> list[int]:
    parent = nodes[i].parent
    pool = (
        nodes[parent].children if parent is not None else [j for j, n in enumerate(nodes) if n.parent is None]
    )
    return [j for j in pool if nodes[j].closed and nodes[j].tag not in ("script", "style")]


def apply_element(src: str, k: int, key: str, op: str) -> tuple[str, str, int | None]:
    """A person's operation on element k → (new source, what was done (one line), the index of the element to keep selected).
    Refused (StaleError) when the preview showed another element there. Moving swaps the element with its neighbour
    element; the white space between them stays where it was."""
    if op not in ELEMENT_OPS:
        raise DocError("모르는 연산입니다.")
    e = locate_element(src, k, key)
    nodes = parse(src)
    outer = src[e.start : e.end]
    did = f"<{e.tag}> '{plain(outer, 40)}' {ELEMENT_OPS[op]}"
    if op == "del":
        span = _own_line(src, e.start, e.end) or (e.start, e.end)
        return src[: span[0]] + src[span[1] :], did, None
    if op == "dup":
        own = _own_line(src, e.start, e.end)
        lead = _newline(src) + src[own[0] : e.start] if own else ""  # on a line of its own: so is the copy
        new = src[: e.end] + lead + outer + src[e.end :]
        return new, did, _index_at(new, e.end + len(lead))
    sibs = _siblings(nodes, e.node)
    at = sibs.index(e.node)
    other = at - 1 if op == "up" else at + 1
    if not 0 <= other < len(sibs):
        raise DocError(
            "더 옮길 자리가 없습니다 — 같은 묶음의 맨 " + ("앞" if op == "up" else "끝") + "입니다."
        )
    a, b = sorted((nodes[e.node], nodes[sibs[other]]), key=lambda n: n.start)
    a_src, b_src = src[a.start : a.end], src[b.start : b.end]  # type: ignore[misc]
    new = src[: a.start] + b_src + src[a.end : b.start] + a_src + src[b.end :]  # type: ignore[misc]
    moved_to = a.start if op == "up" else a.start + len(b_src) + (b.start - a.end)  # type: ignore[operator]
    return new, did, _index_at(new, moved_to)


def _index_at(src: str, start: int) -> int | None:
    for k, e in enumerate(elements(src)):
        if e.start == start:
            return k
    return None


# ── what Claude reads: data: blobs folded, an outline, lines, units, search ──
# A page's inline pictures and fonts (base64 data: URIs) are most of its bytes and say nothing a text edit
# needs: they are shown to Claude as short placeholders, and put back when an edit is written. Claude may
# delete a placeholder (remove a picture) or copy one (duplicate a slide), never change or invent one.
_FOLD = re.compile(r"data:([\w/+.-]+);base64,[A-Za-z0-9+/=]{200,}")
PLACEHOLDER = re.compile(r"⟦DATA#(\d+) [^⟧\n]{0,80}⟧")
READ_MAX = 40000  # characters per read (a 'view_range' with a cap, like Anthropic's text editor tool)
OUTLINE_MAX = 8000
SEARCH_MAX = 60


@dataclass(frozen=True)
class Folded:
    view: str
    blobs: tuple[str, ...]
    tokens: tuple[str, ...]  # the placeholder text of each blob, as shown


def _size(n: int) -> str:
    return f"{n / 1024:.0f}KB" if n >= 1024 else f"{n}B"


@lru_cache(maxsize=KEPT_SOURCES)
def fold(src: str) -> Folded:
    blobs: list[str] = []
    tokens: list[str] = []

    def keep(m: re.Match) -> str:
        blobs.append(m.group(0))
        tokens.append(f"⟦DATA#{len(blobs) - 1} {m.group(1)} {_size(len(m.group(0)))}⟧")
        return tokens[-1]

    view = _FOLD.sub(keep, src)
    return Folded(view, tuple(blobs), tuple(tokens))


def unfold(view: str, folded: Folded) -> str:
    """Put the blobs back. Every placeholder must be one that fold() made, letter for letter."""
    bad = [m.group(0) for m in PLACEHOLDER.finditer(view) if not _known(m, folded)]
    stray = view.count("⟦DATA#") - len(PLACEHOLDER.findall(view))
    if bad or stray:
        raise EditError(
            "자리표(⟦DATA#…⟧)가 바뀌었거나 없는 자리표입니다: "
            + ", ".join(bad[:3] or ["깨진 자리표"])
            + " — 자리표는 글자 그대로 두거나(옮기기·복제) 통째로 지울 수만 있습니다."
        )
    return PLACEHOLDER.sub(lambda m: folded.blobs[int(m.group(1))], view)


def _known(m: re.Match, folded: Folded) -> bool:
    n = int(m.group(1))
    return n < len(folded.tokens) and folded.tokens[n] == m.group(0)


@dataclass(frozen=True)
class Unit:
    n: int  # 1-based, in document order
    node: int
    start: int
    end: int
    label: str


_UNIT_TAGS = {"section", "article", "div", "aside", "main", "li", "figure"}
_UNIT_WORDS = re.compile(r"slide|card|page|step|scene", re.I)
_HEADING = re.compile(r"<(h[1-6])\b[^>]*>([\s\S]*?)</\1>", re.I)


def _first_class(start_tag: str) -> str:
    return ((_attr(start_tag, "class") or "").split() or [""])[0]


def _standing(nodes: list[Node], n: Node) -> Node:
    """The element as it stands beside the other slides: itself — or, for a slide in a drawing of its own
    (<svg><foreignObject><section>, as Marp writes them), that drawing."""
    up = nodes[n.parent] if n.parent is not None else None
    return nodes[up.parent] if up and up.tag == HTML_IN_SVG and up.parent is not None else n


def units(src: str, nodes: list[Node] | None = None) -> list[Unit]:
    """The repeating parts of a deck (slides, cards, pages): the largest group of two or more sibling elements
    with the same tag and first class. Empty when the document has no such repetition."""
    nodes = nodes if nodes is not None else parse(src)
    groups: dict[tuple, list[int]] = {}
    for i, n in enumerate(nodes):
        if n.tag in _UNIT_TAGS and n.closed and not n.opaque and _in_body(nodes, n):
            groups.setdefault((_standing(nodes, n).parent, n.tag, _first_class(src[n.start : n.open_end])), []).append(i)
    best, best_score = None, 0.0
    # the size of what the body shows: scripts and styles inside it do not count
    code = sum(
        n.end - n.start for n in nodes if n.tag in ("script", "style") and n.end and _in_body(nodes, n)
    )  # type: ignore[operator]
    body = max((n.end - n.start for n in nodes if n.tag == "body" and n.end), default=len(src)) - code  # type: ignore[operator]
    for (_, tag, cls), members in groups.items():
        if len(members) < 2:
            continue
        covered = sum((s.end or s.open_end) - s.start for s in (_standing(nodes, nodes[i]) for i in members))
        score = covered * (1.5 if _UNIT_WORDS.search(cls) or tag in ("section", "article") else 1.0)
        if covered >= 0.3 * body and score > best_score:
            best, best_score = members, score
    found = []
    for n, i in enumerate(best or [], start=1):
        outer = src[nodes[i].start : nodes[i].end]
        h = _HEADING.search(outer)
        # the text up to the first heading: carries a number or kicker written above the title ("03 보험사별 …")
        found.append(Unit(n, i, nodes[i].start, nodes[i].end, plain(outer[: h.end()] if h else outer, 80)))  # type: ignore[arg-type]
    return found


def outline(src: str) -> str:
    """A map of the document for Claude: size, title, styles and scripts with their lines, outside resources,
    the units (slides/cards) with their lines and headings, or the top-level body parts when there are none."""
    nodes = parse(src)
    f = fold(src)
    title = re.search(r"<title\b[^>]*>([\s\S]*?)</title>", src, re.I)
    lines = [
        f"크기: {len(src):,}자 · {src.count(chr(10)) + 1}줄"
        + (f" · 접은 그림·서체(data:) {len(f.blobs)}개 {_size(sum(map(len, f.blobs)))}" if f.blobs else ""),
        f"제목(<title>): {plain(title.group(1), 100) if title else '(없음)'}",
    ]
    for n in nodes:
        if n.tag in ("style", "script") and n.closed:
            start_tag = src[n.start : n.open_end]
            ext = _attr(start_tag, "src")
            body = src[n.open_end : n.close_start or n.end]
            shown = len(fold(body).view)
            lines.append(
                f"<{n.tag}> {line_of(src, n.start)}-{line_of(src, n.end)}줄"  # type: ignore[arg-type]
                + (f" 바깥 파일 {ext}" if ext else f" {_size(shown)}")
                + (f"(접기 전 {_size(len(body))})" if shown != len(body) else "")
            )
    for m in re.finditer(r"""<link\b[^>]*\bhref\s*=\s*["']([^"']+)["'][^>]*>""", src, re.I):
        if "stylesheet" in m.group(0).lower():
            lines.append(f"<link stylesheet> {line_of(src, m.start())}줄 {m.group(1)[:120]}")
    found = units(src, nodes)
    if found:
        sample = nodes[found[0].node]
        cls = _first_class(src[sample.start : sample.open_end])
        lines.append(
            f"장 단위: <{sample.tag}{' class=' + cls if cls else ''}> {len(found)}개 — 사람이 'N번째 장'이라 하면 이 번호"
        )
        for u in found:
            tag = src[nodes[u.node].start : nodes[u.node].open_end]
            ident = _attr(tag, "id")
            lines.append(
                f"  [{u.n}] {line_of(src, u.start)}-{line_of(src, u.end)}줄"
                + (f" #{ident}" if ident else "")
                + f" {u.label}"
            )
    else:
        body_i = next((i for i, n in enumerate(nodes) if n.tag == "body"), None)
        top = [
            i
            for i, n in enumerate(nodes)
            if n.parent == body_i and n.closed and n.tag not in ("script", "style")
        ]
        lines.append(f"본문의 맨 위 요소 {len(top)}개:")
        for i in top[:60]:
            n = nodes[i]
            lines.append(
                f"  <{n.tag}> {line_of(src, n.start)}-{line_of(src, n.end)}줄 {plain(src[n.start : n.end], 70)}"
            )  # type: ignore[arg-type]
    text = "\n".join(lines)
    return (
        text
        if len(text) <= OUTLINE_MAX
        else text[:OUTLINE_MAX] + "\n…(개요가 길어 줄임 — html_read·html_search 로 보세요)"
    )


def pure_crlf(src: str) -> bool:
    """Every line break is CRLF: Claude then sees LF (it writes \n), and CRLF is put back when an edit is written.
    A document with mixed line breaks is shown and written as it is."""
    return "\r\n" in src and src.count("\r\n") == src.count("\n")


def _lf(src: str) -> str:
    return src.replace("\r\n", "\n") if pure_crlf(src) else src


def read_lines(src: str, start: int | None = None, end: int | None = None) -> str:
    """Lines start..end (1-based, inclusive) of the folded document, each with its number, capped at READ_MAX characters."""
    view_lines = fold(_lf(src)).view.split("\n")
    a = max(1, start or 1)
    b = min(len(view_lines), end or len(view_lines))
    if a > b:
        raise DocError(f"줄 범위가 맞지 않습니다(문서는 {len(view_lines)}줄).")
    out, used = [], 0
    for i in range(a, b + 1):
        line = f"{i}| {view_lines[i - 1]}"
        if used + len(line) > READ_MAX:
            if not out:  # this one line is longer than a read: its head, and how to see the rest
                out.append(line[:READ_MAX])
                out.append(
                    f"…({i}줄은 {len(view_lines[i - 1]):,}자라 앞 {READ_MAX:,}자만 보였습니다 — 뒷부분은 html_search 로 "
                    f"찾아 그 둘레를 보세요. 다음 줄은 start={i + 1})"
                )
                break
            out.append(f"…(여기까지 {READ_MAX:,}자 — 이어서 읽으려면 start={i})")
            break
        out.append(line)
        used += len(line) + 1
    return "\n".join(out)


def read_unit(src: str, n: int) -> str:
    found = units(src)
    if not found:
        raise DocError("이 문서에는 장 단위가 없습니다 — 줄 번호로 읽어 주세요.")
    if not 1 <= n <= len(found):
        raise DocError(f"{n}번째 장은 없습니다(장은 {len(found)}개).")
    u = found[n - 1]
    return read_lines(src, line_of(src, u.start), line_of(src, u.end))


def search(src: str, text: str) -> str:
    """Lines of the folded document that contain text (ignoring case), with their numbers."""
    if not text:
        raise DocError("찾을 글을 주세요.")
    hits = []
    for i, line in enumerate(fold(_lf(src)).view.split("\n"), start=1):
        at = line.lower().find(text.lower())
        if at >= 0:
            lo = max(0, at - 80)
            hits.append(f"{i}| {'…' if lo else ''}{line[lo : at + len(text) + 120]}")
    if not hits:
        return f"'{text}' 이(가) 든 줄이 없습니다."
    more = f"\n…(그 밖에 {len(hits) - SEARCH_MAX}줄)" if len(hits) > SEARCH_MAX else ""
    return "\n".join(hits[:SEARCH_MAX]) + more


# ── Claude's edit batch ──────────────────────────────────────────────
# One call = one batch, applied in order on the folded view and refused as a whole when any part cannot be
# done or the result would be broken: an old text that is not there or is there more than once, a placeholder
# changed, a changed script that no longer parses, tags that no longer open and close in pairs.
EDIT_SHOW = 70
_SCRIPT = re.compile(r"(<script\b([^>]*)>)([\s\S]*?)(</script\s*>)", re.I)
_JS_TYPES = {"", "text/javascript", "application/javascript", "module", "text/ecmascript"}


def _short(text: str) -> str:
    one = " ".join(text.split())
    return one if len(one) <= EDIT_SHOW else one[: EDIT_SHOW - 1] + "…"


def _scripts(src: str) -> list[tuple[str, bool]]:
    """Inline scripts that a browser runs as JavaScript: (body, is_module)."""
    found = []
    for m in _SCRIPT.finditer(src):
        attrs = m.group(2)
        if re.search(r"\ssrc\s*=", attrs, re.I):
            continue
        kind = re.search(r"""\stype\s*=\s*["']?([^"'\s>]*)""", attrs, re.I)
        kind = (kind.group(1) if kind else "").lower()
        if kind in _JS_TYPES:
            found.append((m.group(3), kind == "module"))
    return found


def scripts_still_run(before: str, after: str, node: str | None) -> None:
    """Refuses a person's edit inside a script that would break it (where node is there to check)."""
    if script_errors(before, after, node)[1]:
        raise DocError("이렇게 고치면 문서의 스크립트가 깨져서 멈췄습니다 — Claude 에게 바꿔 달라고 해 주세요.")


def script_errors(before: str, after: str, node: str | None) -> tuple[bool, list[str]]:
    """Syntax errors in the scripts an edit changed → (checked?, errors). `node --check` reads the script from stdin.
    Without node nothing can be checked: (False, [])."""
    import subprocess

    was = {body for body, _ in _scripts(before)}
    changed = [(body, module) for body, module in _scripts(after) if body not in was and body.strip()]
    if not changed:
        return True, []
    if not node:
        return False, []
    errors = []
    for body, module in changed:
        cmd = [node, *(["--input-type=module"] if module else []), "--check", "-"]
        try:
            done = subprocess.run(
                cmd, input=body, capture_output=True, encoding="utf-8", errors="replace", timeout=15, check=False
            )
        except (OSError, subprocess.TimeoutExpired):
            return False, []
        if done.returncode != 0:
            lines = [line for line in done.stderr.splitlines() if line.strip()]
            what = next((line for line in lines if "Error" in line), lines[-1] if lines else "SyntaxError")
            where = lines[1].strip() if len(lines) > 1 else ""
            errors.append(f"{what.strip()}" + (f" — {where[:120]}" if where and "Error" not in where else ""))
    return True, errors


class _Balance(_Tree):
    """The same tree, counting what does not open and close in pairs."""

    def __init__(self, src: str):
        self.stray: list[str] = []
        self.unclosed: list[str] = []
        super().__init__(src)

    def handle_endtag(self, tag):
        if tag not in VOID:
            if tag not in (self.nodes[i].tag for i in self.stack):
                self.stray.append(tag)
            else:  # elements an outer end tag closes on the way: their own end tag is missing
                for i in reversed(self.stack):
                    if self.nodes[i].tag == tag:
                        break
                    if self.nodes[i].tag not in _IMPLIED_OK:
                        self.unclosed.append(self.nodes[i].tag)
        super().handle_endtag(tag)


def structure_problems(src: str) -> Counter:
    """Tags that are closed without being open, or open and never closed (ends the HTML rules imply excepted)."""
    tree = _Balance(src)
    found = Counter(f"</{t}> 가 여는 태그 없이" for t in tree.stray)
    found.update(f"<{t}> 가 닫히지 않음" for t in tree.unclosed)
    found.update(
        f"<{tree.nodes[i].tag}> 가 닫히지 않음" for i in tree.stack if tree.nodes[i].tag not in _IMPLIED_OK
    )
    return found


_IMPLIED_OK = {
    "html",
    "head",
    "body",
    "p",
    "li",
    "dt",
    "dd",
    "tr",
    "td",
    "th",
    "option",
    "thead",
    "tbody",
    "tfoot",
    "colgroup",
}


def apply_edits(src: str, edits, node: str | None = None) -> tuple[str, list[str]]:
    """Claude's edit batch → (new source, one line per edit done, plus notes). Raises EditError and changes nothing
    when any edit cannot be done or the result would be broken. node: path of the node binary (None: not checked)."""
    if isinstance(edits, dict):
        edits = [edits]
    if not isinstance(edits, list) or not edits:
        raise EditError("받지 않았습니다 — edits 에 {old, new} 를 하나 이상 주세요.")
    crlf = pure_crlf(src)
    original, src = src, _lf(src)
    folded = fold(src)
    view = folded.view
    said = []
    for k, e in enumerate(edits, start=1):
        if not isinstance(e, dict) or not isinstance(e.get("old"), str) or not isinstance(e.get("new"), str):
            raise EditError(
                f"받지 않았습니다 — {k}번째 고치기에 old·new 글자열이 없습니다. 아무것도 바꾸지 않았습니다."
            )
        old, new, every = e["old"], e["new"], bool(e.get("all"))
        if not old:
            raise EditError(
                f"받지 않았습니다 — {k}번째 고치기의 old 가 비어 있습니다. 아무것도 바꾸지 않았습니다."
            )
        count = view.count(old)
        if count == 0:
            raise EditError(
                f"받지 않았습니다 — {k}번째 고치기의 old 를 문서에서 찾지 못했습니다: '{_short(old)}'. "
                "아무것도 바꾸지 않았습니다. html_read 나 html_search 로 지금 글을 글자 그대로 다시 확인하세요(앞의 고치기가 바꾼 뒤의 글입니다)."
            )
        if count > 1 and not every:
            raise EditError(
                f"받지 않았습니다 — {k}번째 고치기의 old 가 {count}곳에 있습니다: '{_short(old)}'. "
                "아무것도 바꾸지 않았습니다. 앞뒤 글을 더 넣어 한 곳만 가리키게 하거나, 모두 바꿀 것이면 all: true 를 주세요."
            )
        line = line_of(view, view.index(old))
        view = view.replace(old, new) if every else view.replace(old, new, 1)
        where = f"{line}줄" + (f" 외 {count - 1}곳" if count > 1 else "")
        said.append(
            f"{where}: '{_short(old)}' → '{_short(new)}'" if new else f"{where}: '{_short(old)}' 지움"
        )
    out = unfold(view, folded)
    if out == src:
        return original, []
    worse = structure_problems(out) - structure_problems(src)
    if worse:
        raise EditError(
            "받지 않았습니다 — 이대로면 태그의 짝이 맞지 않게 됩니다: "
            + ", ".join(list(worse)[:4])
            + ". 아무것도 바꾸지 않았습니다. 여는 태그와 닫는 태그가 함께 들어가게 old·new 를 다시 잡으세요."
        )
    checked, errors = script_errors(src, out, node)
    if errors:
        raise EditError(
            "받지 않았습니다 — 이대로면 스크립트가 문법 오류로 돌지 않습니다: "
            + " / ".join(errors[:2])
            + ". 아무것도 바꾸지 않았습니다. 괄호와 따옴표가 맞게 다시 고치세요."
        )
    if not checked:
        said.append(
            "⚠ 바뀐 스크립트의 문법은 확인하지 못했습니다(서버에 node 가 없습니다) — html_check 로 화면의 오류를 확인하세요."
        )
    if crlf:
        out = out.replace("\r\n", "\n").replace("\n", "\r\n")
    return out, said


# ── swapping a picture ───────────────────────────────────────────────
def set_image_src(src: str, k: int, key: str, new_src: str) -> tuple[str, str]:
    """Put a new address (a data: URI or a relative path) into the src of picked element k, an <img>.
    Only the value of src changes; the rest of the tag stays as written. → (new source, what was done)."""
    e = locate_element(src, k, key)
    if e.tag != "img":
        raise DocError("그림(<img>)을 골라야 바꿀 수 있습니다.")
    if '"' in new_src or "<" in new_src or ">" in new_src:
        raise DocError("그림 주소가 올바르지 않습니다.")
    open_end = parse(src)[e.node].open_end
    start_tag = src[e.start : open_end]
    new_tag = None
    for name, value, _, b in _attr_spans(start_tag):
        if name == "src" and value is not None:
            at = (
                b - len(value) - 2 * (start_tag[b - 1] in "'\"")
            )  # where the value starts, its quotes included
            new_tag = start_tag[:at] + f'"{new_src}"' + start_tag[b:]
            break
    if new_tag is None:
        new_tag = set_attr(start_tag, "src", new_src)
    did = f"<img> '{(_attr(start_tag, 'alt') or '그림')[:40]}' 그림 바꿈"
    return src[: e.start] + new_tag + src[open_end:], did


def _not_in_drawing(nodes: list[Node], e: Element) -> None:
    if _svg_part(nodes, e.node):
        raise DocError("그림(svg) 안에는 넣을 수 없습니다 — 경로 막대에서 svg 를 고른 뒤 넣으세요.")


# ── putting in a new picture ─────────────────────────────────────────
_INSIDE = {
    "li",
    "td",
    "th",
    "dt",
    "dd",
    "figcaption",
    "caption",
}  # a picture goes inside these, not next to them


def insert_image_after(
    src: str, k: int, key: str, address: str, alt: str = ""
) -> tuple[str, str, int | None]:
    """Put a new <img> right after picked element k (inside it, at the end, for a list item or a table cell, where a
    picture next to it would not be valid HTML) → (new source, what was done, the new picture's element index)."""
    e = locate_element(src, k, key)
    if '"' in address or "<" in address or ">" in address:
        raise DocError("그림 주소가 올바르지 않습니다.")
    tag = f'<img src="{address}" alt="{html.escape(alt, quote=True)}" style="max-width:100%">'
    nodes = parse(src)
    _not_in_drawing(nodes, e)
    node = nodes[e.node]
    if e.tag in _INSIDE and node.close_start is not None and node.close_start < node.end:  # type: ignore[operator]
        at = node.close_start
        new = src[:at] + tag + src[at:]
    else:
        own = _own_line(src, e.start, e.end)
        if own:
            indent = src[own[0] : e.start]
            at = e.end + len(_newline(src)) + len(indent)
            new = src[: e.end] + _newline(src) + indent + tag + src[e.end :]
        else:
            at = e.end
            new = src[: e.end] + tag + src[e.end :]
    did = f"<{e.tag}> '{plain(src[e.start : e.end], 40)}' 뒤에 그림 넣음"
    return new, did, _index_at(new, at)


# ── the insert menu (삽입): a table, a list, a line, a new paragraph after the picked element ──
INSERTS = {"table": "표", "ul": "글머리 목록", "ol": "번호 목록", "hr": "가로줄", "p": "새 문단"}


def snippet(what: str, rows: int = 2, cols: int = 2) -> str:
    """The HTML the insert menu puts in (lines joined with \\n; the file's own line breaks are used when written)."""
    if what == "table":
        if not (1 <= rows <= 30 and 1 <= cols <= 12):
            raise DocError("표는 1–30행, 1–12열까지 넣습니다.")
        row = "  <tr>" + "<td></td>" * cols + "</tr>"
        return "\n".join(
            [
                '<table border="1" cellpadding="6" style="border-collapse: collapse; width: 100%">',
                *[row] * rows,
                "</table>",
            ]
        )
    if what in ("ul", "ol"):
        return f"<{what}>\n  <li></li>\n</{what}>"
    if what == "hr":
        return "<hr>"
    if what == "p":
        return "<p></p>"
    raise DocError("모르는 넣기입니다.")


def insert_after(
    src: str, k: int, key: str, what: str, rows: int = 2, cols: int = 2
) -> tuple[str, str, int | None]:
    """Put a new block after picked element k → (new source, what was done, the new element's number). When the picked
    element is inline (a word in bold, a link, a picture in a paragraph) the block goes after the paragraph around it;
    in a list item or a table cell it goes inside, at the end. On a line of its own with the same indent and the file's
    own line break when the element stands on its own line."""
    block = snippet(what, rows, cols)
    e = locate_element(src, k, key)
    nodes = parse(src)
    _not_in_drawing(nodes, e)
    i = e.node
    while (
        nodes[i].tag in INLINE
        and nodes[i].parent is not None
        and nodes[nodes[i].parent].tag not in ("body", "html")
    ):
        i = nodes[i].parent  # type: ignore[assignment]
    node = nodes[i]
    nl = _newline(src)
    if node.tag in _INSIDE and node.close_start is not None and node.close_start < node.end:  # type: ignore[operator]
        at = node.close_start
        text = block.replace("\n", nl)
        new = src[:at] + text + src[at:]
    else:
        own = _own_line(src, node.start, node.end)  # type: ignore[arg-type]
        if own:
            indent = src[own[0] : node.start]
            text = nl + indent + block.replace("\n", nl + indent)
            at = node.end + len(nl) + len(indent)  # type: ignore[operator]
        else:
            text = block.replace("\n", nl)
            at = node.end
        new = src[: node.end] + text + src[node.end :]  # type: ignore[index]
    did = f"<{node.tag}> '{plain(src[node.start : node.end], 40)}' 뒤에 {INSERTS[what]} 넣음"  # type: ignore[index]
    return new, did, _index_at(new, at)  # type: ignore[arg-type]


# ── table rows and columns (Namo's 표 메뉴); merging cells is left to Claude ──
TABLE_OPS = {
    "row_above": "위에 행 넣음", "row_below": "아래에 행 넣음", "row_del": "행 지움",
    "col_left": "왼쪽에 열 넣음", "col_right": "오른쪽에 열 넣음", "col_del": "열 지움",
}  # fmt: skip
_SPAN = re.compile(r"\s(?:rowspan|colspan)\s*=\s*[\"']?\s*0*(?:[2-9]|\d{2,})", re.I)


def _edit_all(src: str, edits: list[tuple[int, int, str]]) -> tuple[str, Callable[[int], int]]:
    """Replace spans of the source (start, end, text) at once → (new source, where a position of the old source is now)."""
    out, last = [], 0
    for a, b, text in sorted(edits):
        out.append(src[last:a])
        out.append(text)
        last = b
    out.append(src[last:])

    def where(pos: int) -> int:
        return pos + sum(
            len(t) - (b - a) for a, b, t in edits if b <= pos
        )  # (put in right before it: it moves on)

    return "".join(out), where


def table_op(src: str, k: int, key: str, op: str) -> tuple[str, str, int | None]:
    """A row or a column of the table around picked element k (a cell, or something in a cell) → (new source, what was
    done, the cell to keep picked). New cells repeat their neighbour's start tag (without id) and are empty; a new row
    repeats its neighbour row with its cells emptied. The rest of the source stays byte for byte."""
    if op not in TABLE_OPS:
        raise DocError("모르는 표 연산입니다.")
    e = locate_element(src, k, key)
    nodes = parse(src)
    i: int | None = e.node
    while i is not None and nodes[i].tag not in ("td", "th"):
        i = nodes[i].parent
    if i is None:
        raise DocError("표의 칸(또는 칸 안의 것)을 골라 주세요.")
    cell = nodes[i]
    tr_i = cell.parent
    if tr_i is None or nodes[tr_i].tag != "tr":
        raise DocError("이 칸의 행을 찾지 못했습니다.")

    def table_of(n: int) -> int | None:
        j = nodes[n].parent
        while j is not None and nodes[j].tag != "table":
            j = nodes[j].parent
        return j

    t_i = table_of(tr_i)
    rows = [j for j, n in enumerate(nodes) if n.tag == "tr" and table_of(j) == t_i and n.end is not None]
    cells = {r: [c for c in nodes[r].children if nodes[c].tag in ("td", "th")] for r in rows}
    table = nodes[t_i] if t_i is not None else None
    if table is not None and _SPAN.search(
        "".join(src[nodes[c].start : nodes[c].open_end] for r in rows for c in cells[r])
    ):
        raise DocError(
            "칸이 합쳐진 표(rowspan·colspan)는 여기서 행·열을 바꾸지 않습니다 — Claude 에게 부탁해 주세요."
        )
    col = cells[tr_i].index(i)
    if op.startswith("col") and len({len(cells[r]) for r in rows}) != 1:
        raise DocError("행마다 칸 수가 달라 열을 맞출 수 없습니다 — Claude 에게 부탁해 주세요.")
    nl = _newline(src)

    def empty_cell(c: int) -> str:
        n = nodes[c]
        return set_attr(src[n.start : n.open_end], "id", None) + src[n.close_start : n.end]  # type: ignore[index]

    edits: list[tuple[int, int, str]] = []
    keep = cell.start
    if op in ("row_above", "row_below"):
        tr = nodes[tr_i]
        parts, last = [], tr.start
        for c in cells[tr_i]:
            n = nodes[c]
            parts.append(src[last : n.start])
            parts.append(empty_cell(c))
            last = n.end  # type: ignore[assignment]
        parts.append(src[last : tr.end])
        row = (
            set_attr("".join(parts)[: tr.open_end - tr.start], "id", None)
            + "".join(parts)[tr.open_end - tr.start :]
        )
        own = _own_line(src, tr.start, tr.end)  # type: ignore[arg-type]
        indent = src[own[0] : tr.start] if own else ""
        if op == "row_above":
            edits.append((tr.start, tr.start, row + (nl + indent if own else "")))
        else:
            edits.append((tr.end, tr.end, (nl + indent if own else "") + row))  # type: ignore[arg-type]
    elif op == "row_del":
        if len(rows) == 1:
            raise DocError("표의 마지막 행은 지울 수 없습니다 — 표를 지우려면 표를 골라 삭제하세요.")
        tr = nodes[tr_i]
        span = _own_line(src, tr.start, tr.end) or (tr.start, tr.end)  # type: ignore[arg-type]
        edits.append((span[0], span[1], ""))  # type: ignore[arg-type]
        keep = table.start if table is not None else tr.start
    else:
        if op == "col_del" and len(cells[tr_i]) == 1:
            raise DocError("표의 마지막 열은 지울 수 없습니다 — 표를 지우려면 표를 골라 삭제하세요.")
        for r in rows:
            c = cells[r][col]
            n = nodes[c]
            own = _own_line(src, n.start, n.end)  # type: ignore[arg-type]
            if op == "col_del":
                span = own or (n.start, n.end)
                edits.append((span[0], span[1], ""))  # type: ignore[arg-type]
                continue
            new = empty_cell(c)
            sep = (nl + src[own[0] : n.start]) if own else ""
            if op == "col_left":
                edits.append((n.start, n.start, new + sep))
            else:
                edits.append((n.end, n.end, sep + new))  # type: ignore[arg-type]
        if op == "col_del":
            keep = table.start if table is not None else cell.start
    out, where = _edit_all(src, edits)
    did = f"<table> {TABLE_OPS[op]}"
    return out, did, _index_at(out, where(keep))


# ── the same element in a later version (the preview was drawn from an older one) ──
MAP_BLOCK_MAX = (
    60000  # characters of a changed run still looked into (tag by tag, then letters up to MAP_CHARS)
)


def _common_prefix(a: str, b: str) -> int:
    lo, hi = 0, min(len(a), len(b))
    while lo < hi:  # (compared in large slices: fast on long documents)
        mid = (lo + hi + 1) // 2
        if a[:mid] == b[:mid]:
            lo = mid
        else:
            hi = mid - 1
    return lo


def _common_suffix(a: str, b: str, limit: int) -> int:
    lo, hi = 0, min(len(a), len(b)) - limit
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if a[len(a) - mid :] == b[len(b) - mid :]:
            lo = mid
        else:
            hi = mid - 1
    return max(lo, 0)


_TOKEN = re.compile(r"<[^<]*|[^<]+")
MAP_CHARS = 8000  # a changed middle this small is matched letter by letter at once


def _units(text: str, level: str) -> list[tuple[int, str]]:
    if level == "line":
        return [(m.start(), m.group(0)) for m in re.finditer(r"[^\n]*\n|[^\n]+$", text)]
    return [(m.start(), m.group(0)) for m in _TOKEN.finditer(text)]


def _map_run(a: str, b: str, off: int, level: str) -> int | None:
    """off in a → the same place in b. Small runs letter by letter; larger ones by lines, then tags (the most common
    lines and tags, like </li>, are set aside by the matcher so this stays quick), then letters inside the changed part."""
    import difflib

    if len(a) <= MAP_CHARS and len(b) <= MAP_CHARS:
        for t, x1, x2, y1, _y2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
            if x1 <= off < x2:
                return y1 + off - x1 if t == "equal" else None
        return None
    ua, ub = _units(a, level), _units(b, level)
    if level == "line" and len(ua) <= 1 and len(ub) <= 1:
        return _map_run(a, b, off, "tag")  # one long line: tag by tag
    at = next((i for i, (start, unit) in enumerate(ua) if start <= off < start + len(unit)), None)
    if at is None:
        return None
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, [u for _, u in ua], [u for _, u in ub]
    ).get_opcodes():
        if not i1 <= at < i2:
            continue
        if op == "equal":
            return ub[j1 + at - i1][0] + off - ua[at][0]
        if op == "delete" or j1 == j2:
            return None
        a_run = a[ua[i1][0] : ua[i2 - 1][0] + len(ua[i2 - 1][1])]
        b_run = b[ub[j1][0] : ub[j2 - 1][0] + len(ub[j2 - 1][1])]
        if level == "tag" and (len(a_run) > MAP_BLOCK_MAX or len(b_run) > MAP_BLOCK_MAX):
            return None
        if level == "tag" and len(a_run) == len(a) and len(b_run) == len(b):
            return None  # nothing in common at the tag level either: no finer match to find
        r = _map_run(a_run, b_run, off - ua[i1][0], "tag")
        return None if r is None else ub[j1][0] + r
    return None


def map_position(old: str, new: str, pos: int) -> int | None:
    """Where a position of the old version is in the new one, or None when that place was removed or rewritten. The
    common beginning and end are set aside first, cut at tag edges (so a removed element is not mistaken for the like
    one next to it), and only the changed middle is matched."""
    p = _common_prefix(old, new)
    p = old.rfind("<", 0, p + 1) if p < len(old) and p < len(new) else p
    p = max(p, 0)
    s = _common_suffix(old, new, p)
    edge = len(old) - s
    if s and edge < len(old) and old[edge] != "<":
        nxt = old.find("<", edge)
        s = len(old) - nxt if nxt >= 0 else 0
    if pos < p:
        return pos
    if pos >= len(old) - s:
        return pos + len(new) - len(old)
    r = _map_run(old[p : len(old) - s], new[p : len(new) - s], pos - p, "line")
    return None if r is None else p + r


def map_element(old: str, new: str, k: int, key: str) -> tuple[int, str] | None:
    """Element k of the old version (with that fingerprint) → its number and fingerprint in the new version, found by
    where its edges went (an element whose text changed is still found). None when it is no longer there, or when it
    is not sure: an element with an identical twin in the old version (the same footer on every slide), or a found
    element that changed and no longer reads like the one clicked — the person then clicks again in the new version."""
    olds = elements(old)
    same = [x for x in olds if x.key == key]
    if len(same) != 1:
        return None
    e = same[0]
    # both of its edges must survive, and the element found must run between them: a removed paragraph whose "<p" lines
    # up with the next paragraph's tag is not taken for it
    start, last = map_position(old, new, e.start), map_position(old, new, e.end - 1)
    if start is None or last is None:
        return None
    for i, f in enumerate(elements(new)):
        if f.start == start:
            if f.tag != e.tag or f.end != last + 1:
                return None
            if f.key != e.key:  # it changed meanwhile: it must still read like the element clicked
                import difflib

                was, now = plain(old[e.start : e.end], 400), plain(new[f.start : f.end], 400)
                kept = sum(b.size for b in difflib.SequenceMatcher(None, was, now).get_matching_blocks())
                if was and now and kept < 0.6 * min(len(was), len(now)):
                    return None
            return i, f.key
    return None


# ── what a version changed, line by line (for "바뀐 곳 보기" under Claude's versions) ──
DIFF_HUNKS = 8
DIFF_LINES = 12
DIFF_WIDTH = 240


def line_diff(before: str, after: str) -> list[dict]:
    """The changed lines between two versions → [{"at": first line in the new version, "old": [...], "new": [...]}].
    data: blobs are shown as their placeholders; at most DIFF_HUNKS places, DIFF_LINES lines a side, long lines cut."""
    import difflib

    a = source_view(before).split("\n")
    b = source_view(after).split("\n")

    def cut(lines: list[str]) -> list[str]:
        out = [ln if len(ln) <= DIFF_WIDTH else ln[:DIFF_WIDTH] + "…" for ln in lines[:DIFF_LINES]]
        if len(lines) > DIFF_LINES:
            out.append(f"…(이하 {len(lines) - DIFF_LINES}줄)")
        return out

    hunks = []
    for op, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        if op == "equal":
            continue
        hunks.append({"at": j1 + 1, "old": cut(a[i1:i2]), "new": cut(b[j1:j2])})
        if len(hunks) == DIFF_HUNKS:
            break
    return hunks


# ── the HTML tab: the source as text, and writing back only what changed ──
# A browser's <textarea> gives its text back with LF line breaks only, and a person edits a few lines of a long
# file. So the tab shows the folded source with LF, and applying compares lines: unchanged lines keep their exact
# bytes (CR included), changed and new lines take the line break of the lines around them, and data: blobs come
# back from their placeholders. Applying the same text changes nothing.
def source_view(src: str) -> str:
    return fold(src).view.replace("\r\n", "\n")


def apply_source(src: str, text: str) -> tuple[str, list[str]]:
    import difflib

    folded = fold(src)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    unfold(text, folded)
    pieces = re.split(r"(\r\n|\r|\n)", src)
    bodies, breaks = pieces[0::2], pieces[1::2]  # line i ends with breaks[i]; the last line has none
    old_lines = re.split(r"\r\n|\r|\n", folded.view)
    new_lines = text.split("\n")
    usual = Counter(breaks).most_common(1)[0][0] if breaks else "\n"

    def near(i: int) -> str:
        return breaks[min(i, len(breaks) - 1)] if breaks else usual

    def back(line: str) -> str:
        return PLACEHOLDER.sub(lambda m: folded.blobs[int(m.group(1))], line)

    out: list[tuple[str, str]] = []
    said: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    ).get_opcodes():
        if tag == "equal":
            out.extend((bodies[i], near(i)) for i in range(i1, i2))
            continue
        out.extend((back(line), near(i1)) for line in new_lines[j1:j2])
        if i2 > i1 and j2 > j1:
            said.append(f"{i1 + 1}–{i2}줄을 고침" if i2 - i1 > 1 else f"{i1 + 1}줄을 고침")
        elif j2 > j1:
            said.append(f"{i1}줄 뒤에 {j2 - j1}줄 넣음")
        else:
            said.append(f"{i1 + 1}–{i2}줄 지움" if i2 - i1 > 1 else f"{i1 + 1}줄 지움")
    new = "".join(body + br for body, br in out[:-1]) + (out[-1][0] if out else "")
    return (src, []) if new == src else (new, said)


def element_lines(src: str, k: int, key: str) -> tuple[int, int] | None:
    """The lines (1-based, inclusive) of picked element k, for selecting it in the HTML tab; None if it moved."""
    try:
        e = locate_element(src, k, key)
    except StaleError:
        return None
    return line_of(src, e.start), line_of(src, e.end)
