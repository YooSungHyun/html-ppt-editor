"""Text that is no block of its own: beside other things in a box (htmldoc.runs), and made by the page's scripts."""

import pytest

from html_ppt_editor import htmldoc, scripted
from html_ppt_editor.htmldoc import DocError, StaleError

ICON = '<svg width="9" height="9"><circle r="4"/></svg>'


def _page(body: str) -> str:
    return f"<!DOCTYPE html><html><head><title>t</title></head><body>{body}</body></html>"


def _runs(body: str) -> list[str]:
    src = _page(body)
    return [src[r.start : r.end] for r in htmldoc.runs(src)]


# ── loose text ──
@pytest.mark.parametrize(
    "body, runs",
    [
        (f"<h1>{ICON} 제목</h1>", ["제목"]),
        (f"<p>앞 {ICON} 뒤 <b>굵게</b> 끝</p>", ["앞", "뒤 <b>굵게</b> 끝"]),
        ("<ul><li>항목<ul><li>안쪽</li></ul></li></ul>", ["항목"]),
        ('<div>62<div class="label">퍼센트</div></div>', ["62"]),
        ("<section>맨글<h2>제목</h2>꼬리<!-- 메모 -->글</section>", ["맨글", "꼬리", "글"]),
        ("<p><o:p></o:p>워드 <st1:place>서울</st1:place> 글</p>", ["워드", "글"]),
        ("글<br>둘째 줄<p>문단</p>", ["글<br>둘째 줄"]),  # directly in <body>
        ("<p>그냥 문단 <b>굵게</b></p><td>칸</td>", []),  # a text block is no loose text
        ("<table>\n 떠도는 글 <tr><td>칸</td></tr></table>", []),  # (a browser moves it out of the table)
    ],
)
def test_loose_text_is_what_stands_between_other_things(body, runs):
    assert _runs(body) == runs


def test_formatting_in_loose_text_belongs_to_it():
    src = _page(f"<p>앞 <b>굵게</b> {ICON} <i>따로</i></p>")
    assert [src[f.inner : f.inner_end] for f in htmldoc.fragments(src)] == [
        "따로"
    ]  # (<b> is part of the run)


def test_typing_in_loose_text_changes_only_it():
    src = _page(f"<ul>\n  <li>{ICON}\n    첫째 <b>항목</b>\n    <ul><li>안쪽</li></ul></li>\n</ul>")
    out, written, w = htmldoc.patch_run(
        src, 0, "첫째 <b>항목</b>", "둘째 <b>항목</b> &amp; <script>x</script>끝"
    )
    assert written == "둘째 <b>항목</b> &amp; x끝"
    assert out == src.replace("첫째 <b>항목</b>", written)
    assert w.key == htmldoc.elements(out)[w.k].key and htmldoc.elements(out)[w.k].tag == "li"
    assert htmldoc.patch_run(src, 0, "첫째 <b>항목</b>", "첫째 <b>항목</b>")[0] == src
    moved, _, _ = htmldoc.patch_run(src, 7, "첫째 <b>항목</b>", "셋째")  # (found by what it holds)
    assert "셋째" in moved
    with pytest.raises(StaleError):
        htmldoc.patch_run(src, 0, "다른 글", "x")
    assert htmldoc.patch_run(_page("맨글<p>문단</p>"), 0, "맨글", "새 글")[2] is None  # directly in <body>


def test_a_buttons_text_is_typed_and_embedded_things_are_picked():
    src = _page(
        "<button>누르기</button><video></video><iframe src='a.html'></iframe><select><option>하나</option></select>"
    )
    assert [src[f.inner : f.inner_end] for f in htmldoc.fragments(src)] == ["누르기"]
    assert [e.tag for e in htmldoc.elements(src)] == [
        "button",
        "video",
        "iframe",
        "select",
    ]  # (not the option)


def test_html_laid_out_in_a_drawing_is_html():
    # the form of every slide of a Marp deck
    slide = '<svg viewBox="0 0 9 9"><foreignObject><section id="{0}"><h1>제목 {0}</h1><p>본문</p></section></foreignObject></svg>'
    src = _page('<div class="marpit">' + slide.format(1) + slide.format(2) + "</div>")
    assert [src[f.inner : f.inner_end] for f in htmldoc.fragments(src)] == [
        "제목 1",
        "본문",
        "제목 2",
        "본문",
    ]
    assert [u.label for u in htmldoc.units(src)] == ["제목 1", "제목 2"]
    h1 = next(k for k, e in enumerate(htmldoc.elements(src)) if e.tag == "h1")
    out, _ = htmldoc.patch_block(src, h1, htmldoc.elements(src)[h1].key, "새 <b>제목</b>")
    assert out == src.replace("제목 1", "새 <b>제목</b>")


# ── text a script made ──
def _edit(src: str, shown: str, new: str, **where) -> str:
    return scripted.write(src, scripted.find(src, shown, **where), new)


@pytest.mark.parametrize(
    "code, shown, new, after",
    [
        ('const s=[{t:"첫 제목"}]', "첫 제목", '새 "제목" \\ 끝', 'const s=[{t:"새 \\"제목\\" \\\\ 끝"}]'),
        ("x('It\\'s on')", "It's on", "It's off", "x('It\\'s off')"),
        ("d.innerHTML=`<h1>제목</h1>`", "제목", "A < B ${x}`", "d.innerHTML=`<h1>A &lt; B \\${x}\\`</h1>`"),
        ("a=`<p>${n}명 방문</p>`", "명 방문", "명 다녀감", "a=`<p>${n}명 다녀감</p>`"),
        ('t="\\uAC00\\uC744"', "가을", "겨울", 't="겨울"'),
        ("r=/[\"']/.test(x); s='제목'", "제목", "새 제목", "r=/[\"']/.test(x); s='새 제목'"),
        ("// 제목\nconst a = b / 2; s = '제목' /* 제목 */", "제목", "새 제목", "// 제목\nconst a = b / 2; s = '새 제목' /* 제목 */"),
        ("s = `첫 줄\n  둘째 줄`", "첫 줄 둘째 줄", "한 줄", "s = `한 줄`"),
    ],
)  # fmt: skip
def test_a_string_of_a_script_is_rewritten_in_its_own_spelling(code, shown, new, after):
    assert _edit(_page(f"<script>{code}</script>"), shown, new) == _page(f"<script>{after}</script>")


@pytest.mark.parametrize(
    "body, shown, after",
    [
        ('<script type="application/json">{"t":"제목"}</script>', "제목", '<script type="application/json">{"t":"새 글"}</script>'),
        ("<textarea hidden># 제목\n\n본문</textarea>", "제목", "<textarea hidden># 새 글\n\n본문</textarea>"),
        ('<script type="text/markdown"># 제목\n본문</script>', "제목", '<script type="text/markdown"># 새 글\n본문</script>'),
        ("<template><h1>제목</h1></template>", "제목", "<template><h1>새 글</h1></template>"),
        ('<script type="text/babel">const A=()=>(<h1 title="제목2">제목</h1>)</script>', "제목",
         '<script type="text/babel">const A=()=>(<h1 title="제목2">새 글</h1>)</script>'),
        ("<h2>제목</h2><nav></nav>", "제목", "<h2>새 글</h2><nav></nav>"),  # a menu a script made of the titles
        ("<section data-title='제목'></section>", "제목", "<section data-title='새 글'></section>"),
    ],
)  # fmt: skip
def test_script_made_text_is_found_where_it_is_written(body, shown, after):
    assert _edit(_page(body), shown, "새 글") == _page(after)


def test_a_number_counted_up_is_changed_in_the_elements_own_data():
    src = _page('<b data-to="62">0</b><b data-to="62">0</b>')
    second = htmldoc.elements(src)[1]
    assert _edit(src, "62", "70", k=1, key=second.key) == _page('<b data-to="62">0</b><b data-to="70">0</b>')


def test_two_records_with_the_same_text_are_told_apart_by_their_neighbours():
    code = '[{n:"가 회사",v:"1위"},{n:"나 회사",v:"1위"},{n:"다 회사",v:"3위"}]'
    src = _page(f"<script>const d={code}</script>")
    out = _edit(src, "1위", "2위", near=["나 회사", "가 회사", "다 회사"])
    assert out == src.replace('나 회사",v:"1위', '나 회사",v:"2위')
    with pytest.raises(DocError, match="2곳"):
        scripted.find(src, "1위")


@pytest.mark.parametrize(
    "body, shown",
    [
        ("<script>a='1'+'6'</script>", "16"),  # put together
        ("<script>a='1622'</script>", "62"),  # a piece of something else
        ("<script>a='제목은 길다'</script>", "제목은"),  # a part of a sentence
        ("<script>제목 = 3</script>", "제목"),  # a name in the code
        ("<script>e.innerHTML='<p class=\"제목\">x</p>'</script>", "제목"),  # an attribute of the markup
        ("<style>/* 제목 */</style>", "제목"),
        ("<p>x</p>", "   "),
    ],
)
def test_what_is_not_there_as_shown_is_refused(body, shown):
    with pytest.raises(DocError, match="Claude"):
        scripted.find(_page(body), shown)


def test_letters_a_place_cannot_hold_are_refused():
    src = _page('<script type="text/babel">const A=()=>(<h1>제목</h1>)</script><script>t="본문"</script>')
    for shown, new in (("제목", "{a}"), ("본문", "</script><b>x</b>")):
        with pytest.raises(DocError, match="쓸 수 없습니다"):
            _edit(src, shown, new)
    assert "a &lt; b" not in _edit(src, "본문", "a < b")  # (a plain string keeps the letter as it is)


def test_strings_of_a_script():
    code = "a=\"x\";b='y\\'z';c=`p${q({k:`in`})}r`;d=/['\"`]/g;e=f/2;// 'no'\n/* \"no\" */g='end'"
    assert [code[a:b] for a, b, _ in scripted.strings(code)] == ["x", "y\\'z", "p", "in", "r", "end"]
    apostrophe = "const a = <p>don't</p>\nb = 'ok'"  # (one that does not end on its line is no string)
    assert [apostrophe[a:b] for a, b, _ in scripted.strings(apostrophe)] == ["ok"]
