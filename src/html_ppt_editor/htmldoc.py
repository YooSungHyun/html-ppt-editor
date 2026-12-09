"""Pure functions on the source text of an uploaded HTML document. No files, no processes (except
`node --check` for script syntax, which is optional).

The source text is the document; what a browser shows is not. A page's scripts rewrite its DOM (wrap
slides, turn markers into links, draw charts), so saving the DOM of the preview would write all of that
back into the user's file. Instead (the backoffice card editor's rule): find each element's place in the
source, put position markers only into the copy that is shown in the preview (`stamp`), and when a person
edits a piece of text, write just that piece back into the source at that place (`patch_fragment`).

  * `parse`            elements with their source positions (start tag, inner, end tag).
  * `fragments`        pieces of text a person can edit in place: an element whose content is text and
                       inline formatting only (a heading, a paragraph, a list item, a cell).
  * `elements`         elements a person can pick, move up/down, duplicate or delete (`apply_element`).
  * `stamp`            the preview copy: `data-hpe-t="n"` on fragments, `data-hpe-e="k"` on elements.
  * `patch_fragment`   write one edited fragment back; refuse when the source changed under it.
"""

import hashlib
import html
import re
from collections import Counter
from dataclasses import dataclass, field
from html.parser import HTMLParser

VOID = {
    "area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr",
}  # fmt: skip
# Inline formatting a text fragment may contain (and keep).
INLINE = {
    "a", "abbr", "b", "bdi", "bdo", "br", "cite", "code", "data", "del", "dfn", "em", "font", "i", "img", "ins",
    "kbd", "mark", "q", "s", "samp", "small", "span", "strike", "strong", "sub", "sup", "time", "u", "var", "wbr",
}  # fmt: skip
# Nothing inside these is edited by hand or picked (their content is not shown as text, or not editable).
OPAQUE = {
    "script", "style", "template", "noscript", "textarea", "select", "option", "title", "head", "iframe",
    "canvas", "video", "audio", "object", "svg", "math", "button", "input",
}  # fmt: skip
# Start tags that close an open element of the same group (the HTML rules for omitted end tags, the common ones).
_IMPLIED_CLOSE = {
    "p": {"p"}, "li": {"li"}, "dt": {"dt", "dd"}, "dd": {"dt", "dd"}, "tr": {"tr", "td", "th"},
    "td": {"td", "th"}, "th": {"td", "th"}, "option": {"option"}, "thead": {"tbody", "tfoot"},
    "tbody": {"thead", "tbody", "tfoot"}, "tfoot": {"thead", "tbody"},
}  # fmt: skip
_BLOCK_STARTS = {
    "address", "article", "aside", "blockquote", "div", "dl", "fieldset", "figure", "footer", "form", "h1", "h2",
    "h3", "h4", "h5", "h6", "header", "hr", "main", "nav", "ol", "p", "pre", "section", "table", "ul",
}  # fmt: skip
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
    depth: int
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
        for name in _IMPLIED_CLOSE.get(tag, ()):  # <li> closes an open <li> of the same list, and so on
            if self.stack and self.nodes[self.stack[-1]].tag == name:
                self._close_top(at)
                break
        if tag in _BLOCK_STARTS and self.stack and self.nodes[self.stack[-1]].tag == "p":
            self._close_top(at)  # a block start closes an open <p>
        parent = self.stack[-1] if self.stack else None
        pnode = self.nodes[parent] if parent is not None else None
        node = Node(
            tag=tag,
            start=at,
            open_end=at + len(raw),
            parent=parent,
            depth=len(self.stack),
            opaque=bool(pnode and pnode.opaque) or tag in OPAQUE,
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


def parse(src: str) -> list[Node]:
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
    """Editable text pieces in source order: the outermost elements whose content is text and inline formatting only."""
    nodes = nodes if nodes is not None else parse(src)
    ok = [
        n.closed
        and n.close_start is not None
        and n.close_start > n.open_end
        and not n.opaque
        and n.tag not in VOID
        and n.tag not in ("html", "body")
        and _in_body(nodes, n)
        and _all_inline(nodes, i)
        and _has_text(nodes, i)
        for i, n in enumerate(nodes)
    ]
    found = []
    for i, n in enumerate(nodes):
        if ok[i] and not (n.parent is not None and ok[n.parent]):
            found.append(Fragment(i, n.tag, n.open_end, n.close_start))  # type: ignore[arg-type]
    return found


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


def elements(src: str, nodes: list[Node] | None = None) -> list[Element]:
    """Elements inside <body> that can be picked: closed (or void), not inside script/svg/... In source order."""
    nodes = nodes if nodes is not None else parse(src)
    found = []
    for i, n in enumerate(nodes):
        if n.end is None or n.tag in ("html", "head", "body", "br", "wbr") or not _in_body(nodes, n):
            continue
        if n.opaque and not (n.tag == "svg" and not (n.parent is not None and nodes[n.parent].opaque)):
            continue  # the <svg> root itself can be picked, nothing inside it
        found.append(Element(i, n.tag, n.start, n.end, _key(src[n.start : n.end])))
    return found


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
    elems = elements(src, nodes)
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
# What a person may put into a fragment by hand: formatting tags (no attributes), <br>, and any start tag that
# was already in that fragment (kept byte for byte: a link, a styled span, a picture). Everything else becomes text.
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


def clean_fragment(new: str, old: str) -> str:
    """The edited fragment, reduced to what a person may write by hand (see above). Text is escaped again."""
    if len(new) > FRAGMENT_MAX:
        raise DocError(f"고친 글이 너무 깁니다({FRAGMENT_MAX}자 이하).")
    # start tags already in the fragment, by name and attributes (a browser may re-quote or re-escape them):
    # written back as they were spelled in the source
    kept = {(e[1], e[3]): e[2] for e in _Events(old).events if e[0] == "start"}
    out: list[str] = []
    open_tags: list[str] = []
    for e in _Events(new).events:
        if e[0] == "text":
            out.append(html.escape(e[1], quote=False))
        elif e[0] == "start":
            tag, raw = e[1], kept.get((e[1], e[3]))
            if raw is not None and tag not in OPAQUE:
                out.append(raw)
                if tag not in VOID:
                    open_tags.append(tag)
            elif tag == "br":
                out.append("<br>")
            elif tag in _FORMAT:
                out.append(f"<{_FORMAT[tag]}>")
                open_tags.append(_FORMAT[tag])
            elif tag in _LINE_BREAKS and out:
                out.append("<br>")
        else:
            tag = _FORMAT.get(e[1], e[1])
            if tag in open_tags:
                while open_tags:  # close what was opened inside it as well
                    top = open_tags.pop()
                    out.append(f"</{top}>")
                    if top == tag:
                        break
    while open_tags:
        out.append(f"</{open_tags.pop()}>")
    text = "".join(out)
    while text.endswith("<br>") and not old.rstrip().endswith(("<br>", "<br/>", "<br />")):
        text = text[: -len("<br>")]  # a trailing line break the editor added on its own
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
    if not 0 <= k < len(elems) or elems[k].key != key:
        raise StaleError("그 사이 문서가 바뀌었습니다 — 화면을 새로 그린 뒤 다시 골라 주세요.")
    return elems[k]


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
    return "\r\n" if "\r\n" in src and src.count("\r\n") == src.count("\n") else "\n"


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
        if own:
            indent = src[own[0] : e.start]
            new = src[: e.end] + _newline(src) + indent + outer + src[e.end :]
        else:
            new = src[: e.end] + outer + src[e.end :]
        return (
            new,
            did,
            _index_at(new, e.end + (len(_newline(src)) + len(src[own[0] : e.start]) if own else 0)),
        )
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
_CLASS = re.compile(r"""\sclass\s*=\s*["']([^"']*)["']""")
_ID = re.compile(r"""\sid\s*=\s*["']([^"']*)["']""")


def _first_class(start_tag: str) -> str:
    m = _CLASS.search(start_tag)
    return m.group(1).split()[0] if m and m.group(1).split() else ""


def units(src: str, nodes: list[Node] | None = None) -> list[Unit]:
    """The repeating parts of a deck (slides, cards, pages): the largest group of two or more sibling elements
    with the same tag and first class. Empty when the document has no such repetition."""
    nodes = nodes if nodes is not None else parse(src)
    groups: dict[tuple, list[int]] = {}
    for i, n in enumerate(nodes):
        if n.tag in _UNIT_TAGS and n.closed and not n.opaque and _in_body(nodes, n):
            groups.setdefault((n.parent, n.tag, _first_class(src[n.start : n.open_end])), []).append(i)
    best, best_score = None, 0.0
    # the size of what the body shows: scripts and styles inside it do not count
    code = sum(
        n.end - n.start for n in nodes if n.tag in ("script", "style") and n.end and _in_body(nodes, n)
    )  # type: ignore[operator]
    body = max((n.end - n.start for n in nodes if n.tag == "body" and n.end), default=len(src)) - code  # type: ignore[operator]
    for (_, tag, cls), members in groups.items():
        if len(members) < 2:
            continue
        covered = sum(nodes[i].end - nodes[i].start for i in members)  # type: ignore[operator]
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
            ext = re.search(r"""\ssrc\s*=\s*["']([^"']+)""", start_tag)
            body = src[n.open_end : n.close_start or n.end]
            shown = len(fold(body).view)
            lines.append(
                f"<{n.tag}> {line_of(src, n.start)}-{line_of(src, n.end)}줄"  # type: ignore[arg-type]
                + (f" 바깥 파일 {ext.group(1)}" if ext else f" {_size(shown)}")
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
            ident = _ID.search(tag)
            lines.append(
                f"  [{u.n}] {line_of(src, u.start)}-{line_of(src, u.end)}줄"
                + (f" #{ident.group(1)}" if ident else "")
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
            done = subprocess.run(cmd, input=body, capture_output=True, text=True, timeout=15, check=False)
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
_SRC_ATTR = re.compile(r"""(\ssrc\s*=\s*)("[^"]*"|'[^']*'|[^\s>]+)""", re.I)


def set_image_src(src: str, k: int, key: str, new_src: str) -> tuple[str, str]:
    """Put a new address (a data: URI or a relative path) into the src of picked element k, an <img>.
    Only the value of src changes; the rest of the tag stays as written. → (new source, what was done)."""
    e = locate_element(src, k, key)
    if e.tag != "img":
        raise DocError("그림(<img>)을 골라야 바꿀 수 있습니다.")
    if '"' in new_src or "<" in new_src or ">" in new_src:
        raise DocError("그림 주소가 올바르지 않습니다.")
    nodes = parse(src)
    start_tag = src[e.start : nodes[e.node].open_end]
    m = _SRC_ATTR.search(start_tag)
    if m:
        new_tag = start_tag[: m.start(2)] + f'"{new_src}"' + start_tag[m.end(2) :]
    else:
        at = _insert_at(nodes[e.node], src) - e.start
        new_tag = start_tag[:at] + f' src="{new_src}"' + start_tag[at:]
    alt = re.search(r"""\salt\s*=\s*["']([^"']*)""", start_tag)
    did = f"<img> '{alt.group(1)[:40] if alt and alt.group(1) else '그림'}' 그림 바꿈"
    return src[: e.start] + new_tag + src[nodes[e.node].open_end :], did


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


# ── the HTML tab: the source as text, and writing back only what changed ──
# A browser's <textarea> gives its text back with LF line breaks only, and a person edits a few lines of a long
# file. So the tab shows the folded source with LF, and applying compares lines: unchanged lines keep their exact
# bytes (CR included), changed and new lines take the line break of the lines around them, and data: blobs come
# back from their placeholders. Applying the same text changes nothing.
def source_view(src: str) -> str:
    return fold(src).view.replace("\r\n", "\n")


def apply_source(src: str, text: str) -> tuple[str, list[str]]:
    """The HTML tab's text (as source_view showed it, then edited) → (new source, what changed). Raises EditError
    for a placeholder that was changed or invented."""
    import difflib

    folded = fold(src)
    text = text.replace("\r\n", "\n").replace("\r", "\n")
    unfold(text, folded)  # every placeholder must be one fold() made (raises otherwise)
    old_lines = folded.view.replace("\r\n", "\n").split("\n")
    src_lines = src.split("\n")  # a CRLF line keeps its "\r" at the end here
    new_lines = text.split("\n")
    if len(src_lines) != len(old_lines):  # cannot happen: folding never adds or removes a line break
        raise EditError("소스를 줄로 맞추지 못했습니다.")
    crlf = sum(1 for line in src_lines[:-1] if line.endswith("\r")) > (len(src_lines) - 1) / 2

    def back(line: str) -> str:
        return PLACEHOLDER.sub(lambda m: folded.blobs[int(m.group(1))], line)

    out: list[str] = []
    said: list[str] = []
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(
        None, old_lines, new_lines, autojunk=False
    ).get_opcodes():
        if tag == "equal":
            out.extend(src_lines[i1:i2])
            continue
        near = src_lines[i1] if i1 < len(src_lines) - 1 else (src_lines[i1 - 1] if i1 > 0 else "")
        cr = "\r" if (near.endswith("\r") if near else crlf) else ""
        for k, line in enumerate(new_lines[j1:j2]):
            last = j1 + k == len(new_lines) - 1
            out.append(back(line) + ("" if last else cr))
        if i2 > i1 and j2 > j1:
            said.append(f"{i1 + 1}–{i2}줄을 고침" if i2 - i1 > 1 else f"{i1 + 1}줄을 고침")
        elif j2 > j1:
            said.append(f"{i1}줄 뒤에 {j2 - j1}줄 넣음")
        else:
            said.append(f"{i1 + 1}–{i2}줄 지움" if i2 - i1 > 1 else f"{i1 + 1}줄 지움")
    new = "\n".join(out)
    return (src, []) if new == src else (new, said)


def element_lines(src: str, k: int, key: str) -> tuple[int, int] | None:
    """The lines (1-based, inclusive) of picked element k, for selecting it in the HTML tab; None if it moved."""
    try:
        e = locate_element(src, k, key)
    except StaleError:
        return None
    return line_of(src, e.start), line_of(src, e.end)
