"""Text the page's scripts put on the screen: where it is written in the source, and writing it there.

A deck made by a script (an array of slides, JSON, React, Markdown in a <textarea>, a <template> that is copied) shows
text that is no element of the source. The letters are in the source all the same, mostly: in a string of a script, in
JSX, in a template, in a data-* attribute. `find` looks for what the person clicked there and `write` puts the new
text in its place, spelled the way that place needs it. Nothing is guessed: text that is not there as it is shown (put
together from pieces, calculated, packed, encrypted), or is there several times with nothing to tell which, is refused
with the reason — Claude can still be asked for it.
"""

import html
import re
from dataclasses import dataclass

from html_ppt_editor import htmldoc
from html_ppt_editor.htmldoc import DocError

TEXT_MAX = 5000
NEAR = 900  # characters around a candidate in which its neighbours on the screen are looked for
NOT_THERE = (
    "이 글은 문서의 스크립트가 만든 것인데, 원본에 이대로 적혀 있지 않습니다(계산했거나 조각을 이어 붙인 글, 압축·암호화된 글). "
    "Claude 에게 바꿔 달라고 해 주세요."
)
SEVERAL = "이 글은 문서의 스크립트가 만든 것인데, 같은 글이 원본의 {n}곳에 있어 어느 것인지 알 수 없습니다. Claude 에게 바꿔 달라고 해 주세요."
NOT_HERE = "이 자리에는 {chars} 를 쓸 수 없습니다(스크립트 안의 글입니다). Claude 에게 바꿔 달라고 해 주세요."

_REGION = re.compile(
    r"(<(script|textarea|template)\b([^>]*)>)([\s\S]*?)(</\2\s*>)", re.I
)  # (a template inside a template ends the outer one early: its text is still looked at, as HTML)
_TYPE = re.compile(r"""\stype\s*=\s*["']?([^"'\s>]*)""", re.I)
_JSX = {"text/babel", "text/jsx", "text/typescript-jsx"}
_MARKUP = re.compile(r"<[a-zA-Z/!]")


@dataclass(frozen=True)
class Place:
    start: int
    end: int
    kind: str  # "js" (in quotes), "jsx", "html", "raw" (a script that is no program), "attr"
    quote: str = ""  # js, attr: the quote around it (jsx: one that may be, if this is a string after all)
    markup: bool = False  # js: the string holds tags, so it is read as HTML


# ── the strings of a script ──
_BEFORE_REGEX = re.compile(r"(?:^|[=(,:;!&|?{}\[+\-*%~^<>]|\b(?:return|typeof|case|in|of|do|else|void|delete))\s*$")


def strings(code: str) -> list[tuple[int, int, str]]:
    """(start, end, quote) of what is inside the quotes of every string in a script; of a template (`…`), its parts
    between the ${…}. A quote that does not end on its line is no string (an apostrophe in JSX text): passed over."""
    found: list[tuple[int, int, str]] = []
    stack: list[int] = []  # open ${ : how many { are open inside each
    i, size, part = 0, len(code), -1  # part: where the current piece of a template begins (-1: not in one)
    while i < size:
        ch = code[i]
        if part >= 0:
            if ch == "\\":
                i += 2
            elif ch == "`":
                found.append((part, i, "`"))
                part, i = -1, i + 1
            elif code.startswith("${", i):
                found.append((part, i, "`"))
                stack.append(0)
                part, i = -1, i + 2
            else:
                i += 1
            continue
        if ch in "\"'":
            end = i + 1
            while end < size and code[end] not in (ch, "\n"):
                end += 2 if code[end] == "\\" else 1
            if end < size and code[end] == ch:
                found.append((i + 1, end, ch))
                i = end
        elif ch == "`":
            part = i + 1
        elif ch == "/" and code[i + 1 : i + 2] == "/":
            end = code.find("\n", i)
            i = end if end >= 0 else size
        elif ch == "/" and code[i + 1 : i + 2] == "*":
            end = code.find("*/", i + 2)
            i = end + 1 if end >= 0 else size
        elif ch == "/" and _BEFORE_REGEX.search(code, max(0, i - 40), i):
            end, group = i + 1, False
            while end < size and code[end] != "\n" and (group or code[end] != "/"):
                group = code[end] == "[" or (group and code[end] != "]")
                end += 2 if code[end] == "\\" else 1
            if end < size and code[end] == "/":
                i = end
        elif stack and ch == "{":
            stack[-1] += 1
        elif stack and ch == "}":
            if stack[-1]:
                stack[-1] -= 1
            else:
                stack.pop()
                part = i + 1
        i += 1
    return found


# ── looking for what is shown ──
def _spelled(shown: str) -> re.Pattern:
    """The text as a source may write it: entities, \\u escapes, quotes with a backslash, any blanks between words."""
    words = []
    for word in shown.split():
        out = []
        for ch in word:
            ways = [re.escape(ch)]
            if ch in "&<>\"' ":
                ways += [re.escape(e) for e in {html.escape(ch), {"'": "&apos;", '"': "&quot;"}.get(ch, "")} - {"", ch}]
            if ch in "\"'`$\\/":
                ways.insert(0, re.escape("\\" + ch))
            if ord(ch) > 126 and ord(ch) <= 0xFFFF:
                ways += [rf"\\u(?i:{ord(ch):04x})", rf"&#{ord(ch)};", rf"&#x(?i:{ord(ch):x});"]
            out.append(ways[0] if len(ways) == 1 else "(?:" + "|".join(ways) + ")")
        words.append("".join(out))
    return re.compile(r"(?:\s|\\n|\\t|\\\n|&nbsp;| )+".join(words))


def _word_edge(src: str, start: int, end: int) -> bool:
    """Not a piece cut out of a longer word or number ("62" in "1622")."""
    before, after = src[start - 1 : start], src[end : end + 1]
    return not (before.isalnum() and src[start].isalnum()) and not (after.isalnum() and src[end - 1].isalnum())


def _in_text(code: str, start: int, end: int) -> bool:
    """Is code[start:end] text between tags (not inside one)?"""
    left = max(code.rfind("<", 0, start), code.rfind(">", 0, start))
    return left < 0 or code[left] == ">" or not _MARKUP.match(code, left)


def _whole(text: str, start: int, end: int, literal: tuple[int, int]) -> bool:
    """Does the string hold just this text, or this text between tags or lines (not a part of a longer sentence)?"""
    a, b = literal
    before = re.sub(r"(?:\s|\\n)+$", "", text[a:start])
    after = re.sub(r"^(?:\s|\\n)+", "", text[end:b])
    ends = not before or before[-1] in ">}" or text[start - 2 : start] == "\\n" or text[start - 1 : start] == "\n"
    return ends and (not after or after[0] in "<$" or text[end : end + 2] == "\\n" or text[end : end + 1] == "\n")


def _places(src: str, shown: str) -> list[Place]:
    pattern = _spelled(shown)
    found: list[Place] = []
    for m in _REGION.finditer(src):
        tag, attrs, start, end = m[2].lower(), m[3], m.start(4), m.end(4)
        code = src[start:end]
        hits = [(h.start(), h.end()) for h in pattern.finditer(code) if _word_edge(code, h.start(), h.end())]
        if not hits:
            continue
        kind = _TYPE.search(attrs)
        kind = kind[1].lower() if kind else ""
        if tag == "script" and (kind in htmldoc._JS_TYPES or kind in _JSX or "json" in kind):
            literals = strings(code)
            for a, b in hits:
                inside = next((x for x in literals if x[0] <= a and b <= x[1]), None)
                if kind in _JSX and re.search(r"[>}]\s*$", code[:a]) and re.match(r"\s*[<{]", code[b:]):
                    found.append(Place(start + a, start + b, "jsx", inside[2] if inside else ""))
                elif inside:
                    body = code[inside[0] : inside[1]]
                    if _in_text(body, a - inside[0], b - inside[0]) and _whole(code, a, b, inside[:2]):
                        found.append(Place(start + a, start + b, "js", inside[2], bool(_MARKUP.search(body))))
        elif tag == "script":  # Markdown, a template of some library …
            found += [Place(start + a, start + b, "raw") for a, b in hits if _in_text(code, a, b)]
        else:
            found += [Place(start + a, start + b, "html") for a, b in hits if tag == "textarea" or _in_text(code, a, b)]
    return found


def _attributes(src: str, shown: str, nodes: list[htmldoc.Node]) -> list[Place]:
    """The data-* attributes of these elements that hold what is shown."""
    found = []
    for node in nodes:
        tag = src[node.start : node.open_end]
        if "data-" not in tag:
            continue
        for name, value, _, b in htmldoc._attr_spans(tag):
            if name.startswith("data-") and value and " ".join(html.unescape(value).split()) == shown:
                quote = tag[b - 1] if tag[b - 1] in "\"'" else ""
                at = node.start + b - len(quote) - len(value)
                found.append(Place(at, at + len(value), "attr", quote))
    return found


def _own(src: str, k: int | None, key: str) -> list[htmldoc.Node]:
    """The clicked element, if it is one of the source (a number a script counts up to stands in its data-*)."""
    if k is None:
        return []
    try:
        return [htmldoc.parse(src)[htmldoc.locate_element(src, k, key).node]]
    except DocError:
        return []


def _in_page(src: str, shown: str) -> list[Place]:
    """In the page itself: a script copied it from there (a table of contents made of the titles)."""
    pattern = _spelled(shown)
    nodes = htmldoc.parse(src)
    spots = [(nodes[f.node].open_end, f.inner_end) for f in htmldoc.fragments(src)]
    spots += [(r.start, r.end) for r in htmldoc.runs(src)]
    return [
        Place(m.start(), m.end(), "html")
        for a, b in spots
        for m in pattern.finditer(src, a, b)
        if not src[a : m.start()].strip() and not src[m.end() : b].strip()
    ]


def find(src: str, shown: str, near: list[str] = (), k: int | None = None, key: str = "") -> Place:
    """The one place of the source the clicked text was made from. near: the texts before and after it on the screen
    (they tell two records of a list apart); k, key: the element of the source it is shown in, if any."""
    shown = " ".join(shown.split())
    if not shown or len(shown) > TEXT_MAX:
        raise DocError(NOT_THERE)
    found = (
        _attributes(src, shown, _own(src, k, key))
        or _places(src, shown)
        or _in_page(src, shown)
        or _attributes(src, shown, htmldoc.parse(src))  # (a menu made of the slides' data-title …)
    )
    if not found:
        raise DocError(NOT_THERE)
    if len(found) > 1:
        found = _nearest(src, found, [" ".join(t.split()) for t in near][:8])
    if len(found) > 1:
        raise DocError(SEVERAL.format(n=len(found)))
    return found[0]


def _nearest(src: str, found: list[Place], near: list[str]) -> list[Place]:
    """Of several places, the one with the most of the text's neighbours written around it, close by."""
    patterns = [_spelled(t) for t in near if t]

    def close_by(p: Place) -> tuple[int, int]:
        away = []
        for pattern in patterns:
            gaps = [
                max(m.start() - p.end, p.start - m.end())
                for m in pattern.finditer(src, max(0, p.start - NEAR), min(len(src), p.end + NEAR))
                if m.end() <= p.start or m.start() >= p.end
            ]
            if gaps:
                away.append(min(gaps))
        return len(away), -sum(away)

    scores = [close_by(p) for p in found]
    best = max(scores)
    return [p for p, s in zip(found, scores, strict=True) if s == best] if best[0] else found


# ── writing it ──
def _refuse(new: str, chars: str) -> None:
    if any(c in new for c in chars):
        raise DocError(NOT_HERE.format(chars=" ".join(chars)))


def write(src: str, place: Place, new: str) -> str:
    """The source with new text in that place, spelled as the place needs."""
    new = " ".join(new.replace("​", "").split())
    if len(new) > TEXT_MAX:
        raise DocError(f"고친 글이 너무 깁니다({TEXT_MAX}자 이하).")
    if place.kind == "js":
        if place.markup:
            new = html.escape(new, quote=False)
        elif _MARKUP.search(new):
            _refuse(new, "<")  # (it may be put in the page as HTML: not known)
        new = new.replace("\\", "\\\\").replace(place.quote, "\\" + place.quote)
        if place.quote == "`":
            new = new.replace("${", "\\${")
    elif place.kind == "jsx":
        _refuse(new, "<>{}" + place.quote)
    elif place.kind == "raw":
        if _MARKUP.search(new):
            _refuse(new, "<")
    elif place.kind == "attr":
        new = html.escape(new, quote=False).replace(place.quote or '"', "&#39;" if place.quote == "'" else "&quot;")
        if not place.quote and re.search(r"[\s=<>`']", new):
            new = f'"{new}"'
    else:
        new = html.escape(new, quote=False)
    return src[: place.start] + new + src[place.end :]
