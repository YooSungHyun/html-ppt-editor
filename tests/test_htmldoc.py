from pathlib import Path

import pytest

from html_ppt_editor import htmldoc
from html_ppt_editor.htmldoc import StaleError

FIX = Path(__file__).parent / "fixtures"
CARD = (FIX / "cardnews.html").read_text(encoding="utf-8")
SLIDES = (FIX / "slides.html").read_text(encoding="utf-8")


def _frag_texts(src):
    return [src[f.inner : f.inner_end] for f in htmldoc.fragments(src)]


# ── stamp ────────────────────────────────────────────────────────────
@pytest.mark.parametrize("src", [CARD, SLIDES])
def test_stamp_removed_gives_back_the_source(src):
    stamped, frag_src, elems = htmldoc.stamp(src)
    assert stamped != src
    assert htmldoc.unstamp(stamped) == src
    assert frag_src == _frag_texts(src)
    assert stamped.count('data-hpe-t="') == len(frag_src)
    assert stamped.count('data-hpe-e="') == len(elems)


def test_stamp_puts_markers_inside_start_tags_including_self_closing():
    src = '<body><p>a<br/>b</p><img src="x.png"/><div>c</div></body>'
    stamped, _, _ = htmldoc.stamp(src)
    assert '<img src="x.png" data-hpe-e="1"/>' in stamped
    assert '<p data-hpe-t="0" data-hpe-e="0">' in stamped


# ── fragments ────────────────────────────────────────────────────────
def test_fragments_of_a_card_deck():
    texts = _frag_texts(CARD)
    assert "가을 소식<br>한눈에 보기" in texts  # h1 with a line break
    assert "<b>01</b> 방문객" in texts  # kicker: text + inline formatting
    assert "<b>12만 명</b>이 다녀갔습니다[^1]" in texts  # li, footnote marker as written in the source
    assert '주말 방문이 <span style="color:#F37321">62%</span>였습니다' in texts
    assert all("data:" not in t for t in texts)  # the <img> logo alone is no text fragment
    assert not any("createElement" in t for t in texts)  # nothing from the script
    assert not any("font-face" in t for t in texts)  # nothing from the style
    assert "근거" in texts  # summary of the refs


def test_outermost_fragment_only():
    src = "<body><p><span>hi <b>there</b></span></p><div><h2>t</h2><p>x</p></div></body>"
    assert _frag_texts(src) == ["<span>hi <b>there</b></span>", "t", "x"]


def test_omitted_end_tags_are_closed_by_the_next_sibling():
    src = "<body><ul><li>one<li>two</ul><p>first<p>second</body>"
    assert _frag_texts(src) == ["one", "two", "first", "second"]


# ── patch_fragment ───────────────────────────────────────────────────
def test_patch_changes_only_that_fragment():
    texts = _frag_texts(CARD)
    n = texts.index("지난달 방문객은<br>12만 명이었습니다")
    out = htmldoc.patch_fragment(CARD, n, texts[n], "지난달 방문객은<br><b>13만 명</b>이었습니다")
    i = CARD.index("지난달 방문객은")
    assert out[:i] == CARD[:i]
    assert out[i:].startswith("지난달 방문객은<br><b>13만 명</b>이었습니다</h2>")
    tail = CARD[CARD.index("</h2>", i) :]
    assert out.endswith(tail)


def test_patch_refuses_when_the_source_changed_under_the_preview():
    texts = _frag_texts(CARD)
    n = texts.index("석 달 연속<br>늘었습니다")
    with pytest.raises(StaleError):
        htmldoc.patch_fragment(CARD, n, "석 달 연속 늘었습니다", "x")  # the preview saw something else
    with pytest.raises(StaleError):
        htmldoc.patch_fragment(CARD, 999, "x", "y")


def test_patch_keeps_existing_tags_byte_for_byte_and_drops_unknown_ones():
    texts = _frag_texts(CARD)
    n = texts.index('주말 방문이 <span style="color:#F37321">62%</span>였습니다')
    new = '주말 방문이 <span style="color: rgb(243, 115, 33);">64%</span>였습니다<script>alert(1)</script><img src=x onerror="alert(2)">'
    out = htmldoc.patch_fragment(CARD, n, texts[n], new)
    changed = out[CARD.index("주말 방문이") :].split("</li>")[0]
    assert "<script" not in changed and "<img" not in changed and "onerror" not in changed
    assert "alert(1)" in changed  # the script's text is kept as plain text, harmless
    # the browser re-spelled the span's colour (rgb for #F37321): the same colour, so the span stays as the source spelled it
    assert '<span style="color:#F37321">64%</span>' in changed


def test_patch_with_the_same_content_spelled_differently_changes_nothing():
    src = '<body><p>A&amp;B&nbsp;<a href="/x" class="k">링크</a></p></body>'
    old = _frag_texts(src)[0]
    same = 'A&amp;B\xa0<a class="k" href="/x">링크</a>'  # what a browser's innerHTML gives back
    assert htmldoc.patch_fragment(src, 0, old, same) == src


def test_patch_turns_editor_lines_into_br_and_drops_a_trailing_one():
    src = "<body><p>one</p></body>"
    out = htmldoc.patch_fragment(src, 0, "one", "one<div>two</div><br>")
    assert out == "<body><p>one<br>two</p></body>"


def test_patch_escapes_text():
    src = "<body><h2>제목</h2></body>"
    out = htmldoc.patch_fragment(src, 0, "제목", "a &lt; b &amp; c")
    assert out == "<body><h2>a &lt; b &amp; c</h2></body>"


# ── elements ─────────────────────────────────────────────────────────
def _elem(src, tag, text):
    for k, e in enumerate(htmldoc.elements(src)):
        if e.tag == tag and text in src[e.start : e.end]:
            return k, e
    raise AssertionError(f"no <{tag}> with {text!r}")


def test_element_list_skips_script_and_style_but_takes_a_drawings_parts():
    src = (
        "<body><div>a<svg><g><text>t</text><rect/></g><style>g{}</style><title>x</title></svg></div>"
        "<script>x</script><style>p{}</style><canvas><b>c</b></canvas></body>"
    )
    tags = [e.tag for e in htmldoc.elements(src)]
    assert tags == ["div", "svg", "g", "text", "rect"]  # (a canvas is not picked, as before)


def test_element_delete_removes_its_whole_line():
    k, e = _elem(SLIDES, "li", "결제 오류가")
    out, did, sel = htmldoc.apply_element(SLIDES, k, e.key, "del")
    assert "결제 오류가" not in out
    assert out == SLIDES.replace("    <li>결제 오류가 두 번 났다</li>\n", "")
    assert sel is None and "지움" in did


def test_element_duplicate_inserts_a_copy_on_its_own_line_and_selects_it():
    k, e = _elem(SLIDES, "section", 'id="s4"')
    out, _, sel = htmldoc.apply_element(SLIDES, k, e.key, "dup")
    assert out.count('id="s4"') == 2
    assert out.count("<section") == SLIDES.count("<section") + 1
    copy = htmldoc.elements(out)[sel]
    assert (
        copy.tag == "section"
        and copy.start > e.start
        and out[copy.start : copy.end] == SLIDES[e.start : e.end]
    )


def test_element_up_and_down_swap_with_the_neighbour():
    k, e = _elem(SLIDES, "section", 'id="s3"')
    up, _, sel = htmldoc.apply_element(SLIDES, k, e.key, "up")
    assert up.index('id="s3"') < up.index('id="s2"')
    assert sorted(up) == sorted(SLIDES)  # nothing lost, nothing added
    moved = htmldoc.elements(up)[sel]
    assert 'id="s3"' in up[moved.start : moved.end]
    back, _, _ = htmldoc.apply_element(up, sel, moved.key, "down")
    assert back == SLIDES


def test_element_move_at_the_edge_is_refused():
    k, e = _elem(SLIDES, "section", 'id="s1"')
    with pytest.raises(htmldoc.DocError):
        htmldoc.apply_element(SLIDES, k, e.key, "up")


def test_element_stale_key_is_refused():
    k, e = _elem(SLIDES, "h2", "잘한 점")
    with pytest.raises(StaleError):
        htmldoc.apply_element(SLIDES, k, "0" * 12, "del")
    changed = SLIDES.replace(
        "<h2>핵심 지표</h2>", "<h2>핵심</h2><p>new</p>"
    )  # an element was added before it: the very element is still found by its fingerprint
    assert "<h2>잘한 점</h2>" not in htmldoc.apply_element(changed, k, e.key, "del")[0]
    twice = SLIDES.replace(
        "<h2>핵심 지표</h2>", "<h2>잘한 점</h2>"
    )  # now two elements are exactly it: which one is not known
    with pytest.raises(StaleError):
        htmldoc.apply_element(twice, k + 5, e.key, "del")


def test_describe_element_hides_data_and_caps_length():
    k, e = _elem(CARD, "img", "data:image/png")
    d = htmldoc.describe_element(CARD, htmldoc.elements(CARD)[k])
    assert d["tag"] == "img" and "base64,…" in d["snippet"] and len(d["snippet"]) < 200
    k, e = _elem(CARD, "div", 'class="deck"')
    assert htmldoc.describe_element(CARD, e)["text"].startswith("[그림] 가을 소식 ⏎ 한눈에 보기")
    long = "<body><div>" + "<p>문단</p>" * 1000 + "</div></body>"
    d = htmldoc.describe_element(long, htmldoc.elements(long)[0])
    assert len(d["snippet"]) < htmldoc.SNIPPET_MAX + 40 and d["snippet"].endswith("자 줄임)")


# ── fold / outline / read / search ──────────────────────────────────
def test_fold_hides_every_data_blob_and_unfold_restores_the_source():
    f = htmldoc.fold(CARD)
    assert len(f.blobs) == 2  # the font and the logo
    assert "base64," not in f.view and "⟦DATA#0 font/woff2" in f.view and "⟦DATA#1 image/png" in f.view
    assert htmldoc.unfold(f.view, f) == CARD


def test_unfold_refuses_changed_or_invented_placeholders_but_allows_delete_and_copy():
    f = htmldoc.fold(CARD)
    with pytest.raises(htmldoc.EditError):
        htmldoc.unfold(f.view.replace(f.tokens[1], f.tokens[1].replace("image/png", "image/jpeg")), f)
    with pytest.raises(htmldoc.EditError):
        htmldoc.unfold(f.view + "⟦DATA#7 image/png 1KB⟧", f)
    with pytest.raises(htmldoc.EditError):
        htmldoc.unfold(f.view.replace(f.tokens[1], f.tokens[1][:-1]), f)  # a broken placeholder
    deleted = htmldoc.unfold(f.view.replace(f.tokens[1], ""), f)
    assert f.blobs[1] not in deleted and f.blobs[0] in deleted
    copied = htmldoc.unfold(f.view + f.tokens[1], f)
    assert copied.count(f.blobs[1]) == 2


@pytest.mark.parametrize(
    "src, n, first, third",
    [
        (CARD, 5, "[그림] 가을 소식 ⏎ 한눈에 보기", "02 월별 추이 석 달 연속 ⏎ 늘었습니다"),
        (SLIDES, 6, "2026 하반기 서비스 회고", "잘한 점"),
    ],
)
def test_units_find_the_slides_or_cards(src, n, first, third):
    found = htmldoc.units(src)
    assert len(found) == n
    assert found[0].label == first and found[2].label == third


def test_a_plain_page_has_no_units_and_the_outline_lists_top_elements():
    page = "<html><body><h1>안내</h1><p>첫 문단</p><p>둘째 문단</p><footer>끝</footer></body></html>"
    assert htmldoc.units(page) == []
    assert "본문의 맨 위 요소 4개" in htmldoc.outline(page)


def test_outline_reads_and_search_show_no_base64():
    out = htmldoc.outline(CARD)
    assert "장 단위: <section class=card> 5개" in out and "[4] 45-50줄" in out
    assert "<script> 59-69줄" in out
    unit = htmldoc.read_unit(CARD, 4)
    assert unit.startswith("45|") and "야간 개장" in unit and unit.rstrip().endswith("</section>")
    assert "base64," not in htmldoc.read_lines(CARD) and "⟦DATA#0" in htmldoc.read_lines(CARD, 8, 8)
    assert htmldoc.search(CARD, "방문객").count("\n") == 2  # three lines
    with pytest.raises(htmldoc.DocError):
        htmldoc.read_unit(CARD, 6)


def test_read_is_capped():
    big = "<body>" + "\n".join(f"<p>{i} " + "가" * 100 + "</p>" for i in range(2000)) + "</body>"
    text = htmldoc.read_lines(big)
    assert len(text) <= htmldoc.READ_MAX + 200 and "이어서 읽으려면 start=" in text


# ── apply_edits (Claude's batch) ─────────────────────────────────────
NODE = __import__("shutil").which("node")


def test_edit_batch_changes_only_the_old_texts():
    out, said = htmldoc.apply_edits(
        SLIDES,
        [
            {"old": "<h2>잘한 점</h2>", "new": "<h2>잘한 점 세 가지</h2>"},
            {
                "old": "    <li>안드로이드 출시가 3주 늦었다</li>\n",
                "new": "    <li>안드로이드 출시가 3주 늦었다</li>\n    <li>고객센터 대기 시간이 길었다</li>\n",
            },
        ],
    )
    expect = SLIDES.replace("<h2>잘한 점</h2>", "<h2>잘한 점 세 가지</h2>").replace(
        "    <li>안드로이드 출시가 3주 늦었다</li>\n",
        "    <li>안드로이드 출시가 3주 늦었다</li>\n    <li>고객센터 대기 시간이 길었다</li>\n",
    )
    assert out == expect
    assert said[0].startswith("37줄: '<h2>잘한 점</h2>'")


def test_edit_all_replaces_every_place():
    out, said = htmldoc.apply_edits(SLIDES, {"old": "#1e293b", "new": "#1e3a8a", "all": True})
    assert out == SLIDES.replace("#1e293b", "#1e3a8a")
    out, said = htmldoc.apply_edits(SLIDES, [{"old": "<li>", "new": "<li class='x'>", "all": True}])
    assert out.count("<li class='x'>") == SLIDES.count("<li>") and "외 " in said[0]


@pytest.mark.parametrize(
    "edits, why",
    [
        ({"old": "없는 글", "new": "x"}, "찾지 못했습니다"),
        ({"old": "<li>", "new": "<li class='x'>"}, "곳에 있습니다"),
        ({"old": "", "new": "x"}, "비어 있습니다"),
        (
            [{"old": "<h2>잘한 점</h2>", "new": "<h2>A</h2>"}, {"old": "없는 글", "new": "x"}],
            "2번째",
        ),  # the first is undone too
        ({"old": "<h2>잘한 점</h2>", "new": "<h2>잘한 점"}, "짝이 맞지 않게"),
        ({"old": '<section class="slide" id="s4">', "new": ""}, "짝이 맞지 않게"),
        (
            {"old": '  </ul>\n  <span class="num">3</span>', "new": '  <span class="num">3</span>'},
            "짝이 맞지 않게",
        ),
        ("not a list", "하나 이상"),
    ],
)
def test_edit_batch_is_refused_whole(edits, why):
    with pytest.raises(htmldoc.EditError, match=why):
        htmldoc.apply_edits(SLIDES, edits)


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_edit_that_breaks_a_script_is_refused_and_a_good_one_passes():
    with pytest.raises(htmldoc.EditError, match="문법 오류"):
        htmldoc.apply_edits(
            SLIDES, {"old": "var slides = document", "new": "var slides = (document"}, node=NODE
        )
    out, said = htmldoc.apply_edits(
        SLIDES,
        {"old": "var y = window.scrollY, h = 588;", "new": "var y = window.scrollY, h = 600;"},
        node=NODE,
    )
    assert "h = 600" in out and not any("확인하지 못했습니다" in s for s in said)


def test_without_node_a_script_change_is_applied_with_a_warning():
    out, said = htmldoc.apply_edits(SLIDES, {"old": "h = 588", "new": "h = 600"}, node=None)
    assert "h = 600" in out and "확인하지 못했습니다" in said[-1]


def test_edit_keeps_folded_blobs_and_may_delete_a_picture():
    f = htmldoc.fold(CARD)
    logo = f'<img class="logo" src="{f.tokens[1]}" alt="로고" width="48" height="48">'
    assert logo in f.view
    out, _ = htmldoc.apply_edits(
        CARD, {"old": "<h1>가을 소식<br>한눈에 보기</h1>", "new": "<h1>가을 소식</h1>"}
    )
    assert out == CARD.replace("<h1>가을 소식<br>한눈에 보기</h1>", "<h1>가을 소식</h1>")
    out, _ = htmldoc.apply_edits(CARD, {"old": "    " + logo + "\n", "new": ""})
    assert f.blobs[1] not in out and f.blobs[0] in out
    with pytest.raises(htmldoc.EditError, match="자리표"):
        htmldoc.apply_edits(CARD, {"old": f.tokens[1], "new": "⟦DATA#1 image/png 9KB⟧"})


def test_an_edit_that_changes_nothing_reports_nothing():
    assert htmldoc.apply_edits(SLIDES, {"old": "잘한 점", "new": "잘한 점"}) == (SLIDES, [])


# ── set_image_src ────────────────────────────────────────────────────
def test_image_swap_changes_only_the_src_value():
    k, e = _elem(CARD, "img", "img/night.jpg")
    out, did = htmldoc.set_image_src(CARD, k, e.key, "img/up-0123456789abcdef.png")
    assert out == CARD.replace('src="img/night.jpg"', 'src="img/up-0123456789abcdef.png"')
    assert "야간 개장 사진" in did
    k, e = _elem(CARD, "img", "data:image/png")
    out, _ = htmldoc.set_image_src(CARD, k, e.key, "data:image/jpeg;base64,AAAA")
    assert 'class="logo" src="data:image/jpeg;base64,AAAA" alt="로고"' in out
    assert htmldoc.fold(CARD).blobs[0] in out  # the font is untouched


def test_image_swap_refuses_non_images_bad_addresses_and_stale_keys():
    k, e = _elem(CARD, "h2", "석 달 연속")
    with pytest.raises(htmldoc.DocError, match="그림"):
        htmldoc.set_image_src(CARD, k, e.key, "img/x.png")
    k, e = _elem(CARD, "img", "img/night.jpg")
    with pytest.raises(htmldoc.DocError, match="주소"):
        htmldoc.set_image_src(CARD, k, e.key, 'x.png" onerror="alert(1)')
    with pytest.raises(StaleError):
        htmldoc.set_image_src(CARD, k, "f" * 12, "img/x.png")


def test_image_swap_adds_a_src_when_there_was_none():
    src = '<body><img alt="빈 그림"></body>'
    out, _ = htmldoc.set_image_src(src, 0, htmldoc.elements(src)[0].key, "img/a.png")
    assert out == '<body><img alt="빈 그림" src="img/a.png"></body>'


def test_crlf_document_takes_multi_line_edits_written_with_lf_and_stays_crlf():
    crlf = SLIDES.replace("\n", "\r\n")
    assert "\r" not in htmldoc.read_unit(crlf, 4) and htmldoc.read_unit(crlf, 4) == htmldoc.read_unit(
        SLIDES, 4
    )
    old = "  <ul>\n    <li>결제 오류가 두 번 났다</li>\n"
    new = "  <ul>\n    <li>결제 오류가 한 번 났다</li>\n"
    out, said = htmldoc.apply_edits(crlf, {"old": old, "new": new})
    assert out == crlf.replace("결제 오류가 두 번 났다", "결제 오류가 한 번 났다")
    assert out.count("\r\n") == crlf.count("\r\n") and "\n" not in out.replace("\r\n", "")


def test_mixed_line_breaks_are_left_as_they_are():
    mixed = SLIDES.replace("<h2>잘한 점</h2>\n", "<h2>잘한 점</h2>\r\n")
    out, _ = htmldoc.apply_edits(mixed, {"old": "<h2>잘한 점</h2>\r\n", "new": "<h2>잘한 점!</h2>\r\n"})
    assert out == mixed.replace("잘한 점</h2>", "잘한 점!</h2>")


@pytest.mark.skipif(NODE is None, reason="node is not installed")
def test_only_javascript_is_syntax_checked_and_modules_as_modules():
    page = (
        '<body><p>x</p><script type="application/ld+json">{"name": "a"}</script>'
        '<script type="module">import {a} from "./a.js"; export const b = a;</script>'
        '<script type="text/template"><div>{{ name }}</div></script></body>'
    )
    out, _ = htmldoc.apply_edits(
        page, {"old": '{"name": "a"}', "new": '{"name": "b",}'}, node=NODE
    )  # not JS: not checked
    assert '{"name": "b",}' in out
    out, _ = htmldoc.apply_edits(
        page, {"old": "export const b = a;", "new": "export const b = a + 1;"}, node=NODE
    )
    assert "a + 1" in out
    with pytest.raises(htmldoc.EditError, match="문법 오류"):
        htmldoc.apply_edits(page, {"old": "export const b = a;", "new": "export const b = (a;"}, node=NODE)
    out, _ = htmldoc.apply_edits(page, {"old": "{{ name }}", "new": "{{ title }}"}, node=NODE)
    assert "{{ title }}" in out


def test_plain_keeps_words_whole_across_formatting_tags():
    assert (
        htmldoc.plain("<p>매주 <b>금요일</b> <i>저녁 9시</i>까지</p><p>둘째</p>")
        == "매주 금요일 저녁 9시까지 둘째"
    )


def test_a_fragment_is_found_by_its_content_when_earlier_ones_moved():
    texts = _frag_texts(CARD)
    n = texts.index("다음 호는 11월 1일에 나옵니다.")
    shifted = CARD.replace(
        "<h2>석 달 연속<br>늘었습니다</h2>",
        "<h2>석 달 연속<br>늘었습니다</h2>\n    <p>Claude 가 넣은 문단</p>",
    )
    out = htmldoc.patch_fragment(shifted, n, "다음 호는 11월 1일에 나옵니다.", "다음 호는 곧 나옵니다.")
    assert out == shifted.replace("다음 호는 11월 1일에 나옵니다.", "다음 호는 곧 나옵니다.")
    twice = CARD.replace(
        "<p>다음 호는 11월 1일에 나옵니다.</p>",
        "<p>다음 호는 11월 1일에 나옵니다.</p><p>다음 호는 11월 1일에 나옵니다.</p>",
    )
    twice = twice.replace("<h2>석 달 연속<br>늘었습니다</h2>", "<h2>석 달 연속<br>늘었습니다</h2><p>x</p>")
    with pytest.raises(StaleError):  # two places hold it: which one is not known
        htmldoc.patch_fragment(twice, n, "다음 호는 11월 1일에 나옵니다.", "y")


# ── insert_image_after ───────────────────────────────────────────────
def test_insert_picture_after_an_element_on_its_own_line():
    k, e = _elem(SLIDES, "h2", "아쉬운 점")
    out, did, sel = htmldoc.insert_image_after(SLIDES, k, e.key, "img/up-0123456789abcdef.png", "새 그림")
    assert out == SLIDES.replace(
        "  <h2>아쉬운 점</h2>\n",
        '  <h2>아쉬운 점</h2>\n  <img src="img/up-0123456789abcdef.png" alt="새 그림" style="max-width:100%">\n',
    )
    new = htmldoc.elements(out)[sel]
    assert new.tag == "img" and "up-0123456789abcdef" in out[new.start : new.end]
    assert "그림 넣음" in did


def test_insert_picture_inside_a_list_item_and_inline():
    k, e = _elem(SLIDES, "li", "결제 오류가")
    out, _, sel = htmldoc.insert_image_after(SLIDES, k, e.key, "data:image/png;base64,AAAA")
    assert (
        '<li>결제 오류가 두 번 났다<img src="data:image/png;base64,AAAA" alt="" style="max-width:100%"></li>'
        in out
    )
    assert htmldoc.elements(out)[sel].tag == "img"
    src = "<body><p>a</p><p>b</p></body>"
    out, _, _ = htmldoc.insert_image_after(src, 0, htmldoc.elements(src)[0].key, "x.png")
    assert out == '<body><p>a</p><img src="x.png" alt="" style="max-width:100%"><p>b</p></body>'


def test_insert_picture_refuses_bad_addresses_and_stale_keys():
    k, e = _elem(SLIDES, "h2", "아쉬운 점")
    with pytest.raises(htmldoc.DocError, match="주소"):
        htmldoc.insert_image_after(SLIDES, k, e.key, 'x.png" onerror="alert(1)')
    with pytest.raises(StaleError):
        htmldoc.insert_image_after(SLIDES, k, "0" * 12, "x.png")


def test_duplicate_and_insert_keep_a_crlf_file_crlf():
    crlf = SLIDES.replace("\n", "\r\n")
    k, e = _elem(crlf, "li", "결제 오류가")
    out, _, sel = htmldoc.apply_element(crlf, k, e.key, "dup")
    assert htmldoc.pure_crlf(out) and out.count("결제 오류가") == 2
    assert "결제 오류가" in out[htmldoc.elements(out)[sel].start : htmldoc.elements(out)[sel].end]
    k, e = _elem(crlf, "h2", "아쉬운 점")
    out, _, sel = htmldoc.insert_image_after(crlf, k, e.key, "x.png")
    assert htmldoc.pure_crlf(out) and htmldoc.elements(out)[sel].tag == "img"


# ── the HTML tab: apply_source ───────────────────────────────────────
def _src_edit(src, change):
    view = htmldoc.source_view(src)
    return htmldoc.apply_source(src, change(view))


def test_source_view_is_lf_and_folded_and_applying_it_unchanged_changes_nothing():
    crlf = CARD.replace("\n", "\r\n")
    view = htmldoc.source_view(crlf)
    assert "\r" not in view and "base64," not in view
    assert htmldoc.apply_source(crlf, view) == (crlf, [])


def test_source_edit_in_a_crlf_file_adds_and_deletes_lines_and_stays_crlf():
    crlf = SLIDES.replace("\n", "\r\n")
    out, said = _src_edit(
        crlf,
        lambda v: v.replace("    <li>결제 오류가 두 번 났다</li>\n", "").replace(
            "<h2>잘한 점</h2>\n", "<h2>잘한 점</h2>\n  <p>새 줄 1</p>\n  <p>새 줄 2</p>\n"
        ),
    )
    assert htmldoc.pure_crlf(out)
    assert "결제 오류가" not in out and "<p>새 줄 1</p>\r\n  <p>새 줄 2</p>\r\n" in out
    untouched = [ln for ln in crlf.split("\r\n") if "결제 오류가" not in ln]
    assert all(ln in out.split("\r\n") for ln in untouched)  # every other line byte for byte
    assert len(said) == 2


def test_source_edit_keeps_blobs_and_mixed_line_breaks():
    mixed = CARD.replace("<h2>석 달 연속<br>늘었습니다</h2>\n", "<h2>석 달 연속<br>늘었습니다</h2>\r\n")
    out, _ = _src_edit(mixed, lambda v: v.replace("다음 호는 11월 1일에", "다음 호는 11월 2일에"))
    assert out == mixed.replace(
        "다음 호는 11월 1일에", "다음 호는 11월 2일에"
    )  # the one CRLF line kept, blobs back
    with pytest.raises(htmldoc.EditError):
        _src_edit(CARD, lambda v: v.replace("⟦DATA#1", "⟦DATA#9"))


def test_source_deleting_a_picture_line_drops_its_blob():
    f = htmldoc.fold(CARD)
    out, _ = _src_edit(CARD, lambda v: "\n".join(ln for ln in v.split("\n") if 'class="logo"' not in ln))
    assert f.blobs[1] not in out and f.blobs[0] in out


def test_element_lines_for_the_html_tab():
    k, e = _elem(SLIDES, "section", 'id="s3"')
    assert htmldoc.element_lines(SLIDES, k, e.key) == (36, 44)
    assert htmldoc.element_lines(SLIDES, k, "0" * 12) is None


# ── typing like a word processor: empty blocks, toolbar styles, links, splitting with Enter ──
def _el(src, tag, has=""):
    return next(
        (k, e) for k, e in enumerate(htmldoc.elements(src)) if e.tag == tag and has in src[e.start : e.end]
    )


def test_empty_text_blocks_can_be_typed_into_but_empty_boxes_cannot():
    src = '<body><p></p><table><tr><td> </td><td><br></td></tr></table><div class="overlay"></div><li></li></body>'
    tags = [f.tag for f in htmldoc.fragments(src)]
    assert tags == ["p", "td", "td", "li"]  # an empty <div> (an overlay, a spacer) is not text


def test_toolbar_span_styles_are_kept_cleaned_and_fonts_must_be_the_documents():
    src = "<style>@font-face{font-family:'Pretendard';src:url(x.woff2)}</style><body><p>가나다</p></body>"
    k, e = _el(src, "p")
    new = (
        '가<span style="color: rgb(208, 48, 48); background-color: #ffee00;">나</span>'
        '<span style="font-family: &quot;Pretendard&quot;; font-size: 1.25em;">다</span>'
        '<span style="font-family: Comic Sans MS;">라</span><span style="position: fixed; color: red">마</span>'
    )
    out, w = htmldoc.patch_block(src, k, e.key, new)
    assert '<span style="color: #d03030; background-color: #ffee00">나</span>' in out
    assert '<span style="font-family: &quot;Pretendard&quot;; font-size: 1.25em">다</span>' in out
    assert "Comic" not in out and "</span>라<span" in out  # a typeface the document lacks: just the text
    assert "position" not in out and '<span style="color: red">마</span>' in out
    assert htmldoc.document_fonts(src) == ["Pretendard"]
    link = '<link href="https://fonts.googleapis.com/css2?family=Noto+Sans+KR:wght@400;700&amp;family=Gowun+Dodum&display=swap" rel="stylesheet">'
    assert htmldoc.document_fonts(link) == ["Noto Sans KR", "Gowun Dodum"]


def test_links_need_a_safe_address_and_a_kept_span_changes_only_the_changed_declaration():
    src = '<body><p>보기 <span class="hl" style="color:#F37321;--w:2">강조</span></p></body>'
    k, e = _el(src, "p")
    out, _ = htmldoc.patch_block(
        src,
        k,
        e.key,
        '<a href="javascript:alert(1)">보기</a> <span class="hl" style="color: rgb(0, 0, 255); --w:2">강조</span>',
    )
    assert "javascript" not in out and "<a" not in out
    assert (
        '<span class="hl" style="color: #0000ff;--w:2">강조</span>' in out
    )  # the other declaration stays as spelled
    out, _ = htmldoc.patch_block(
        src,
        k,
        e.key,
        '<a href="https://example.com/a?b=1&amp;c=2">보기</a> <span class="hl" style="color:#F37321;--w:2">강조</span>',
    )
    assert '<a href="https://example.com/a?b=1&amp;c=2">보기</a>' in out
    assert htmldoc.safe_href("mailto:a@b.c") and htmldoc.safe_href("#s3") and htmldoc.safe_href("../x.html")
    assert (
        not htmldoc.safe_href("data:text/html,x")
        and not htmldoc.safe_href("vbscript:x")
        and not htmldoc.safe_href(' x" onclick="')
    )


def test_alignment_and_paragraph_style_change_only_the_start_and_end_tag():
    src = '<body>\n  <p class="lead" style="--lh:1.4">본문</p>\n  <p>다음</p>\n</body>'
    k, e = _el(src, "p", "본문")
    out, w = htmldoc.patch_block(src, k, e.key, "본문", align="center", tag="h2")
    assert (
        out
        == '<body>\n  <h2 class="lead" style="--lh:1.4; text-align: center">본문</h2>\n  <p>다음</p>\n</body>'
    )
    assert (w.k, w.src, w.shift) == (k, "본문", 0)
    back, _ = htmldoc.patch_block(out, w.k, w.key, "본문", align="", tag="p")
    assert back == src
    k2, e2 = _el(src, "p", "다음")
    with pytest.raises(htmldoc.DocError):
        htmldoc.patch_block(
            "<body><ul><li>a</li></ul></body>",
            1,
            htmldoc.elements("<body><ul><li>a</li></ul></body>")[1].key,
            "a",
            tag="h2",
        )
    unchanged, _ = htmldoc.patch_block(src, k2, e2.key, "다음")
    assert unchanged == src


def test_enter_splits_a_block_without_copying_its_id_on_its_own_line():
    src = '<body>\r\n    <p id="intro" class="x">첫째 둘째</p>\r\n    <p>끝</p>\r\n</body>'
    k, e = _el(src, "p", "첫째")
    out, head, tail = htmldoc.split_block(src, k, e.key, "첫째 ", "둘째")
    assert (
        out
        == '<body>\r\n    <p id="intro" class="x">첫째 </p>\r\n    <p class="x">둘째</p>\r\n    <p>끝</p>\r\n</body>'
    )
    assert (head.k, tail.k, tail.src, tail.shift_from, tail.shift) == (k, k + 1, "둘째", k + 1, 1)
    assert htmldoc.elements(out)[tail.k].key == tail.key
    # the new block can be typed into at once by its number (Enter at the end: an empty block)
    out2, h2, t2 = htmldoc.split_block(out, tail.k, tail.key, "둘째", "")
    assert '<p class="x">둘째</p>\r\n    <p class="x"></p>\r\n    <p>끝</p>' in out2
    out3, w = htmldoc.patch_block(out2, t2.k, t2.key, "셋째<br>")
    assert '<p class="x">셋째</p>' in out3 and "\n" not in out3.replace("\r\n", "")


def test_enter_at_the_end_of_a_heading_makes_a_paragraph_and_in_a_list_an_item():
    src = '<body><h2 id="t">제목</h2><ul><li class="i">하나</li></ul></body>'
    k, e = _el(src, "h2")
    out, _, tail = htmldoc.split_block(src, k, e.key, "제목", "", as_p=True)
    assert out.startswith('<body><h2 id="t">제목</h2><p></p><ul>') and tail.src == ""
    with pytest.raises(htmldoc.DocError):
        htmldoc.split_block(
            src, k, e.key, "제", "목", as_p=True
        )  # in the middle of a heading: a heading again
    k, e = _el(src, "li")
    out, _, _ = htmldoc.split_block(src, k, e.key, "하", "나")
    assert '<li class="i">하</li><li class="i">나</li>' in out


def test_a_table_cell_is_never_split_and_an_item_without_an_end_tag_stays_so():
    src = "<body><table><tr><td>a b</td></tr></table><ul><li>x y<li>z</ul></body>"
    k, e = _el(src, "td")
    with pytest.raises(htmldoc.DocError, match="Shift"):
        htmldoc.split_block(src, k, e.key, "a ", "b")
    k, e = _el(src, "li", "x y")
    out, _, tail = htmldoc.split_block(src, k, e.key, "x ", "y")
    assert "<ul><li>x <li>y<li>z</ul>" in out
    assert [f.tag for f in htmldoc.fragments(out)][-3:] == ["li", "li", "li"]


def test_backspace_joins_a_block_with_the_one_before_it_the_opposite_of_enter():
    src = '<body>\r\n  <p id="a" class="x">첫째 둘째</p>\r\n  <p>끝</p>\r\n</body>'
    k, e = _el(src, "p", "첫째")
    out, _, tail = htmldoc.split_block(src, k, e.key, "첫째 ", "둘째")
    back, w = htmldoc.join_blocks(out, tail.k, tail.key, "첫째 둘째")
    assert back == src and (w.k, w.src, w.shift) == (k, "첫째 둘째", -1)
    k2, e2 = _el(src, "p", "첫째")
    with pytest.raises(htmldoc.DocError, match="이을"):
        htmldoc.join_blocks(src, k2, e2.key, "x")  # the first block of its box: nothing before it
    mixed = "<body><div><p>a</p>text<p>b</p></div><table><tr><td>c</td><td>d</td></tr></table></body>"
    kb, eb = _el(mixed, "p", ">b<")
    with pytest.raises(htmldoc.DocError):
        htmldoc.join_blocks(mixed, kb, eb.key, "ab")  # text between them
    kd, ed = _el(mixed, "td", ">d<")
    with pytest.raises(htmldoc.DocError):
        htmldoc.join_blocks(mixed, kd, ed.key, "cd")  # table cells are never joined


def test_the_font_box_lists_fonts_the_css_names_besides_the_ones_it_brings():
    src = (
        "<style>@font-face{font-family:'Pretendard'} body{font-family: 'Noto Sans KR', \"Malgun Gothic\", sans-serif}"
        ' h1{font-family:var(--title), serif}</style><p style="font-family: Gowun Dodum">x</p>'
    )
    assert htmldoc.document_fonts(src) == ["Pretendard", "Noto Sans KR", "Malgun Gothic", "Gowun Dodum"]


# ── properties (속성): the start (and end) tag only ──
def test_props_set_single_declarations_and_keep_the_others():
    src = '<body>\n  <p class="lead" style="--lh:1.4">본문</p>\n</body>'
    k, e = _el(src, "p")
    out, did, sel = htmldoc.set_props(
        src, k, e.key, {"text-align": "center", "line-height": "1.6", "color": "rgb(208, 48, 48)"}
    )
    assert (
        out
        == '<body>\n  <p class="lead" style="--lh:1.4; text-align: center; line-height: 1.6; color: #d03030">본문</p>\n</body>'
    )
    assert sel == k and "정렬 center" in did
    k, e = _el(out, "p")
    back, _, _ = htmldoc.set_props(out, k, e.key, {"text-align": None, "line-height": None, "color": None})
    assert back == src
    k, e = _el(src, "p")
    with pytest.raises(htmldoc.DocError, match="줄 간격"):
        htmldoc.set_props(src, k, e.key, {"line-height": "1; background:url(x)"})
    with pytest.raises(htmldoc.DocError, match="너비"):
        htmldoc.set_props(src, k, e.key, {"width": "50%; color: red"})


def test_moving_and_resizing_write_only_the_elements_own_declarations():
    # dragging (as in PowerPoint): an offset from where the element lies, and a size, in its start tag only
    src = '<body>\r\n  <div class="box" style="color: red">상자</div>\r\n  <p>글</p>\r\n</body>'
    k, e = _el(src, "div")
    out, did, sel = htmldoc.set_props(
        src, k, e.key, {"translate": "12px -40.5px", "width": "320px", "min-height": "80px"}
    )
    assert out == src.replace(
        'style="color: red"', 'style="color: red; translate: 12px -40.5px; width: 320px; min-height: 80px"'
    )
    assert "위치 12px -40.5px" in did and sel == k
    k, e = _el(out, "div")
    again, _, _ = htmldoc.set_props(out, k, e.key, {"translate": "calc(50% + 12px) 0px"})
    assert 'translate: calc(50% + 12px) 0px;' in again
    k, e = _el(src, "p")
    para, _, _ = htmldoc.set_props(src, k, e.key, {"width": "200px", "height": "auto"})  # a text box is sized too
    assert '<p style="width: 200px; height: auto">글</p>' in para
    for bad in ("12px; color: red", "expression(1)", "calc(1px + 2px; x)", "12px 3px 4px", "url(x)"):
        with pytest.raises(htmldoc.DocError, match="위치"):
            htmldoc.set_props(src, k, e.key, {"translate": bad})


def test_picture_size_alt_and_link_and_a_links_address():
    src = '<body><p><img src="a.png" alt="옛"></p><p><a href="/x" class="k">글</a></p></body>'
    k, e = _el(src, "img")
    out, _, sel = htmldoc.set_props(
        src, k, e.key, {"width": "50%", "height": "auto"}, {"alt": "새 그림"}, link="https://example.com/"
    )
    assert (
        '<p><a href="https://example.com/"><img src="a.png" alt="새 그림" style="width: 50%; height: auto"></a></p>'
        in out
    )
    assert htmldoc.elements(out)[sel].tag == "img"
    k2, e2 = _el(out, "img")
    out2, _, sel2 = htmldoc.set_props(out, k2, e2.key, link="")  # the link taken off, the picture stays
    assert (
        '<p><img src="a.png" alt="새 그림" style="width: 50%; height: auto"></p>' in out2
        and htmldoc.elements(out2)[sel2].tag == "img"
    )
    ka, ea = _el(src, "a")
    with pytest.raises(htmldoc.DocError, match="링크"):
        htmldoc.set_props(src, ka, ea.key, attrs={"href": "javascript:alert(1)"})
    out3, _, _ = htmldoc.set_props(src, ka, ea.key, attrs={"href": "#s3"})
    assert '<a href="#s3" class="k">글</a>' in out3


def test_list_kind_and_cell_vertical_alignment():
    src = '<body><ul class="x"><li>a</li></ul><table><tr><td>b</td></tr></table></body>'
    k, e = _el(src, "ul")
    out, _, _ = htmldoc.set_props(src, k, e.key, tag="ol")
    assert '<ol class="x"><li>a</li></ol>' in out
    k, e = _el(src, "td")
    out, _, _ = htmldoc.set_props(src, k, e.key, {"vertical-align": "middle"})
    assert '<td style="vertical-align: middle">b</td>' in out
    k, e = _el(src, "li")
    with pytest.raises(htmldoc.DocError):
        htmldoc.set_props(src, k, e.key, {"vertical-align": "top"})


# ── the insert menu ──
def test_insert_a_table_into_a_crlf_file_stays_crlf_and_on_its_own_lines():
    src = "<body>\r\n  <h2>분기</h2>\r\n  <p>끝</p>\r\n</body>"
    k, e = _el(src, "h2")
    out, did, sel = htmldoc.insert_after(src, k, e.key, "table", rows=2, cols=3)
    assert out == (
        '<body>\r\n  <h2>분기</h2>\r\n  <table border="1" cellpadding="6" style="border-collapse: collapse; width: 100%">\r\n'
        "    <tr><td></td><td></td><td></td></tr>\r\n    <tr><td></td><td></td><td></td></tr>\r\n  </table>\r\n  <p>끝</p>\r\n</body>"
    )
    assert (
        "\n" not in out.replace("\r\n", "") and htmldoc.elements(out)[sel].tag == "table" and "표 넣음" in did
    )
    assert [f.tag for f in htmldoc.fragments(out)].count("td") == 6  # the empty cells can be typed into


def test_insert_after_an_inline_element_goes_after_its_paragraph_and_inside_a_list_item():
    src = "<body><p>앞 <b>굵게</b> 뒤</p><ul><li>항목</li></ul></body>"
    k, e = _el(src, "b")
    out, _, sel = htmldoc.insert_after(src, k, e.key, "hr")
    assert (
        out == "<body><p>앞 <b>굵게</b> 뒤</p><hr><ul><li>항목</li></ul></body>"
        and htmldoc.elements(out)[sel].tag == "hr"
    )
    k, e = _el(src, "li")
    out, _, sel = htmldoc.insert_after(src, k, e.key, "p")
    assert out == "<body><p>앞 <b>굵게</b> 뒤</p><ul><li>항목<p></p></li></ul></body>"
    out, _, _ = htmldoc.insert_after(src, *_el(src, "p")[:1], _el(src, "p")[1].key, "ol")
    assert "<p>앞 <b>굵게</b> 뒤</p><ol>\n  <li></li>\n</ol><ul>" in out
    with pytest.raises(htmldoc.DocError):
        htmldoc.insert_after(src, k, e.key, "table", rows=99, cols=2)


# ── table rows and columns ──
TABLE = (
    "<body>\n<table>\n  <thead>\n    <tr><th>분기</th><th>매출</th></tr>\n  </thead>\n  <tbody>\n"
    '    <tr class="r"><td id="c1">1분기</td><td><b>120</b></td></tr>\n  </tbody>\n</table>\n</body>'
)


def test_table_rows_repeat_the_row_with_empty_cells_and_without_ids():
    k, e = _el(TABLE, "b")  # something inside a cell
    out, did, sel = htmldoc.table_op(TABLE, k, e.key, "row_below")
    assert (
        '<tr class="r"><td id="c1">1분기</td><td><b>120</b></td></tr>\n    <tr class="r"><td></td><td></td></tr>\n'
        in out
    )
    assert (
        "아래에 행" in did
        and htmldoc.elements(out)[sel].tag == "td"
        and "<b>120</b>" in out[htmldoc.elements(out)[sel].start :][:20]
    )
    out, _, _ = htmldoc.table_op(TABLE, k, e.key, "row_above")
    assert '<tbody>\n    <tr class="r"><td></td><td></td></tr>\n    <tr class="r"><td id="c1">' in out
    out, _, _ = htmldoc.table_op(TABLE, k, e.key, "row_del")
    assert "1분기" not in out and "<th>분기</th>" in out and "    <tr" in out


def test_a_column_puts_a_th_in_the_head_and_a_td_in_the_body():
    k, e = _el(TABLE, "td", "1분기")
    out, _, sel = htmldoc.table_op(TABLE, k, e.key, "col_right")
    assert "<tr><th>분기</th><th></th><th>매출</th></tr>" in out
    assert '<tr class="r"><td id="c1">1분기</td><td></td><td><b>120</b></td></tr>' in out
    assert htmldoc.elements(out)[sel].tag == "td" and "1분기" in out[htmldoc.elements(out)[sel].start :][:20]
    out, _, sel = htmldoc.table_op(TABLE, k, e.key, "col_left")
    assert "<tr><th></th><th>분기</th>" in out and '<tr class="r"><td></td><td id="c1">1분기' in out
    assert "1분기" in out[htmldoc.elements(out)[sel].start :][:20]  # the picked cell stays picked
    out, _, _ = htmldoc.table_op(TABLE, k, e.key, "col_del")
    assert "<tr><th>매출</th></tr>" in out and '<tr class="r"><td><b>120</b></td></tr>' in out


def test_table_ops_refuse_merged_cells_and_the_last_row_or_column():
    merged = '<body><table><tr><td rowspan="2">a</td><td>b</td></tr><tr><td>c</td></tr></table></body>'
    k, e = _el(merged, "td", ">b<")
    with pytest.raises(htmldoc.DocError, match="rowspan"):
        htmldoc.table_op(merged, k, e.key, "col_left")
    one = "<body><table><tr><td>a</td></tr></table></body>"
    k, e = _el(one, "td")
    with pytest.raises(htmldoc.DocError, match="마지막 열"):
        htmldoc.table_op(one, k, e.key, "col_del")
    with pytest.raises(htmldoc.DocError, match="마지막 행"):
        htmldoc.table_op(one, k, e.key, "row_del")
    k, e = _el(one, "table")
    out, _, _ = htmldoc.table_op(one, *_el(one, "td")[:1], _el(one, "td")[1].key, "row_below")
    assert out == "<body><table><tr><td>a</td></tr><tr><td></td></tr></table></body>"
    with pytest.raises(htmldoc.DocError, match="칸"):
        htmldoc.table_op(
            "<body><p>x</p></body>", 0, htmldoc.elements("<body><p>x</p></body>")[0].key, "row_below"
        )


def test_the_browsers_font_marks_are_written_as_spans_and_a_second_format_keeps():
    # colour then bold on the same word: the browser leaves <font color><b>…</b></font> (the page no longer rewrites
    # it, so the selection survives for the second button) — written as a span with the bold inside
    src = "<style>@font-face{font-family:'Pretendard'}</style><body><p>제품팀 2월</p></body>"
    k, e = _el(src, "p")
    out, _ = htmldoc.patch_block(src, k, e.key, '제품팀 <font color="#00aa00"><b>2월</b></font>')
    assert '<p>제품팀 <span style="color: #00aa00"><b>2월</b></span></p>' in out
    out, _ = htmldoc.patch_block(
        src,
        k,
        e.key,
        '<font style="font-size: 1.25em;"><i>제품팀</i></font> <font face="Pretendard">2월</font>',
    )
    assert (
        '<span style="font-size: 1.25em"><i>제품팀</i></span> <span style="font-family: Pretendard">2월</span>'
        in out
    )
    out, _ = htmldoc.patch_block(
        src, k, e.key, '<font style="">제품팀</font> 2월'
    )  # a size taken off: nothing left
    assert "<p>제품팀 2월</p>" in out


def test_typing_keeps_the_sources_entity_spelling():
    src = "<body><p>A&nbsp;B &copy; 2026&#8203;</p></body>"
    k, e = _el(src, "p")
    out, _ = htmldoc.patch_block(src, k, e.key, "A\xa0B © 2026​!")
    assert "<p>A&nbsp;B &copy; 2026&#8203;!</p>" in out
    plain_src = "<body><p>가</p></body>"
    k, e = _el(plain_src, "p")
    out, _ = htmldoc.patch_block(
        plain_src, k, e.key, "가\xa0나"
    )  # a browser's no-break space: visible as &nbsp;
    assert "<p>가&nbsp;나</p>" in out


# ── the same element in a later version ──
def test_an_element_is_found_in_a_later_version_by_where_it_went():
    old = '<body>\n<section><p>머리</p><p class="foot">끝 1</p></section>\n<section><p>본문</p><p class="foot">끝 2</p></section>\n</body>'
    elems = htmldoc.elements(old)
    second_foot = next(k for k, e in enumerate(elems) if old[e.start : e.end] == '<p class="foot">끝 2</p>')
    # a slide added in front, and the first slide's text changed: the second footer is still itself
    new = old.replace("<body>\n", "<body>\n<section><p>새 장</p></section>\n").replace(
        "<p>머리</p>", "<p>머리 (고침)</p>"
    )
    k, key = htmldoc.map_element(old, new, second_foot, elems[second_foot].key)
    ne = htmldoc.elements(new)[k]
    assert new[ne.start : ne.end] == '<p class="foot">끝 2</p>'
    # an element whose own text changed is still found
    k0 = next(k for k, e in enumerate(elems) if "머리" in old[e.start : e.end] and e.tag == "p")
    k1, _ = htmldoc.map_element(old, new, k0, elems[k0].key)
    assert "머리 (고침)" in new[htmldoc.elements(new)[k1].start : htmldoc.elements(new)[k1].end]


def test_an_element_with_an_identical_twin_is_not_guessed():
    # the same footer on every slide; the first slide's title changed and a slide with the same footer put in after
    # it: matching could take the new slide's footer for the first one — so twins are never guessed
    old = (
        '<body>\n<section><h2>첫 장</h2><p class="foot">같은 꼬리말</p></section>\n'
        '<section><h2>둘째 장</h2><p class="foot">같은 꼬리말</p></section>\n</body>'
    )
    new = old.replace("<h2>첫 장</h2>", "<h2>첫 장 (고침)</h2>").replace(
        "</section>\n<section><h2>둘째",
        '</section>\n<section><h2>새 장</h2><p class="foot">같은 꼬리말</p></section>\n<section><h2>둘째',
        1,
    )
    elems = htmldoc.elements(old)
    for k, e in enumerate(elems):
        if 'class="foot"' in old[e.start : e.end] and e.tag == "p":
            assert htmldoc.map_element(old, new, k, e.key) is None


def test_a_large_change_with_nothing_in_common_is_not_found_and_does_not_hang():
    old = "<body><div>" + "<i>a</i>" * 1500 + "</div><p>끝</p></body>"
    new = "<body><div>" + "<b>z</b>" * 1500 + "</div><p>끝</p></body>"
    elems = htmldoc.elements(old)
    k = next(k for k, e in enumerate(elems) if e.tag == "i")
    assert htmldoc.map_element(old, new, k, elems[k].key) is None
    kp = next(k for k, e in enumerate(elems) if e.tag == "p")
    assert htmldoc.map_element(old, new, kp, elems[kp].key) is not None


def test_a_removed_element_is_never_taken_for_its_neighbour():
    old = (
        '<body>\n<section><h2>셋째 장</h2><p>지울 문단</p><p class="foot">같은 꼬리말</p></section>\n</body>'
    )
    new = old.replace("<p>지울 문단</p>", "")
    elems = htmldoc.elements(old)
    k = next(k for k, e in enumerate(elems) if "지울 문단" in old[e.start : e.end] and e.tag == "p")
    assert htmldoc.map_element(old, new, k, elems[k].key) is None
    twins = '<body><p class="foot">A</p><p class="foot">B</p></body>'
    one = twins.replace('<p class="foot">A</p>', "")
    elems = htmldoc.elements(twins)
    ka = next(k for k, e in enumerate(elems) if ">A<" in twins[e.start : e.end])
    kb = next(k for k, e in enumerate(elems) if ">B<" in twins[e.start : e.end])
    assert htmldoc.map_element(twins, one, ka, elems[ka].key) is None
    kb2, _ = htmldoc.map_element(twins, one, kb, elems[kb].key)
    assert ">B<" in one[htmldoc.elements(one)[kb2].start : htmldoc.elements(one)[kb2].end]


def test_finding_an_element_in_a_document_written_on_one_line_is_quick():
    import time

    items = "".join(f'<li class="i">항목 {n}</li>' for n in range(3000))
    old = f"<body><ul>{items}</ul><p>끝</p></body>"  # ~90K characters, one line
    new = old.replace('<li class="i">항목 5</li>', '<li class="i">항목 5 (고침)</li>').replace(
        "<p>끝</p>", "<p>끝!</p>"
    )
    elems = htmldoc.elements(old)
    k = next(k for k, e in enumerate(elems) if old[e.start : e.end] == '<li class="i">항목 2500</li>')
    t = time.time()
    k2, _ = htmldoc.map_element(old, new, k, elems[k].key)
    assert time.time() - t < 2
    ne = htmldoc.elements(new)[k2]
    assert new[ne.start : ne.end] == '<li class="i">항목 2500</li>'
    k5 = next(k for k, e in enumerate(elems) if old[e.start : e.end] == '<li class="i">항목 5</li>')
    k5b, _ = htmldoc.map_element(old, new, k5, elems[k5].key)
    assert "항목 5 (고침)" in new[htmldoc.elements(new)[k5b].start : htmldoc.elements(new)[k5b].end]


def test_a_found_element_that_changed_must_still_read_like_the_one_clicked():
    # the same place, the same tags, but the words were all replaced (by Claude, say): not taken as the one clicked
    old = '<body>\n<p class="x">처음에 있던 긴 문장입니다</p>\n<p>끝</p>\n</body>'
    new = old.replace("처음에 있던 긴 문장입니다", "전혀 새로 쓴 다른 글")
    elems = htmldoc.elements(old)
    k = next(k for k, e in enumerate(elems) if 'class="x"' in old[e.start : e.end])
    assert htmldoc.map_element(old, new, k, elems[k].key) is None
    # a few words added: still the same text
    grown = old.replace("처음에 있던 긴 문장입니다", "처음에 있던 긴 문장입니다 (덧붙임)")
    assert htmldoc.map_element(old, grown, k, elems[k].key) is not None


def test_typing_in_a_block_ignores_the_previews_marks_on_its_pieces():
    # a picked chip carries the preview's frame (class hpe-sel) and number (data-hpe-e); a piece let go of may keep an
    # empty class: none of it is the document's, and no tag is dropped or rewritten for it
    old = '<span class="chip">개발</span><b>굵게</b><img src="a.png" alt="">'
    new = '<span class="chip hpe-sel" data-hpe-e="5">개발X</span><b class="">굵게</b><img src="a.png" alt="" class="">'
    assert htmldoc.clean_fragment(new, old) == '<span class="chip">개발X</span><b>굵게</b><img src="a.png" alt="">'
    # a class the source had empty stays as it was spelled
    assert htmldoc.clean_fragment('<span class="">a</span>', '<span class="">a</span>') == '<span class="">a</span>'


def test_a_saved_block_lists_the_elements_inside_it():
    src = '<body>\n<div class="chips"><span class="chip">계획</span><span class="chip"><b>개발</b></span></div>\n<p>끝</p>\n</body>'
    k, e = _el(src, "div", "계획")
    out, w = htmldoc.patch_block(src, k, e.key, '<span class="chip">계획</span><span class="chip"><b>개발</b>X</span>')
    after = htmldoc.elements(out)
    assert [t for _, _, t in w.inner] == ["span", "span", "b"]
    assert [i for i, _, _ in w.inner] == [k + 1, k + 2, k + 3]
    assert all(after[i].key == key for i, key, _ in w.inner)
    assert after[k + 4].tag == "p"  # (the element after the block is not inside it)


def test_a_saved_block_lists_the_elements_around_it_with_their_new_fingerprints():
    src = '<body>\n<section id="s"><div class="card"><p>글</p></div></section>\n<p>끝</p>\n</body>'
    k, e = _el(src, "p", "글")
    out, w = htmldoc.patch_block(src, k, e.key, "글자")
    after = htmldoc.elements(out)
    assert [t for _, _, t in w.outer] == ["div", "section"]  # innermost first
    assert all(after[i].key == key for i, key, _ in w.outer)
    assert all(htmldoc.elements(src)[i].key != key for i, key, _ in w.outer)  # (they changed with it)


DRAWING = (
    '<body>\n<div class="viz"><svg viewBox="0 0 1600 540" class="sv">\n'
    '  <text x="80" y="42" fill="#eef0f3">누적 CSM 적립액</text>\n'
    '  <g class="f"><rect x="430" y="46" width="180" height="50"/><text x="520" y="79">감독<tspan>규제</tspan></text></g>\n'
    "  <style>.f{opacity:1}</style>\n"
    "</svg></div>\n<p>끝</p>\n</body>"
)


def test_a_drawings_parts_are_picked_and_its_text_is_typed_letters_only():
    tags = [e.tag for e in htmldoc.elements(DRAWING)]
    assert tags == ["div", "svg", "text", "g", "rect", "text", "tspan", "p"]  # (not its style)
    k, e = _el(DRAWING, "text", "누적")
    out, w = htmldoc.patch_block(DRAWING, k, e.key, "누적 CSM 잔액 &amp; 합계")
    assert out == DRAWING.replace(">누적 CSM 적립액<", ">누적 CSM 잔액 &amp; 합계<")
    assert [t for _, _, t in w.outer] == ["svg", "div"]
    for bad in ("<b>굵게</b>", "a<br>b"):
        with pytest.raises(htmldoc.DocError):
            htmldoc.patch_block(DRAWING, k, e.key, bad)
    with pytest.raises(htmldoc.DocError):
        htmldoc.patch_block(DRAWING, k, e.key, "x", align="center")
    k2, e2 = _el(DRAWING, "text", "감독")  # (a text with a tspan in it: not typed as a whole)
    with pytest.raises(htmldoc.DocError):
        htmldoc.patch_block(DRAWING, k2, e2.key, "감독규제")
    k3, e3 = _el(DRAWING, "tspan", "규제")
    out3, _ = htmldoc.patch_block(DRAWING, k3, e3.key, "규정")
    assert out3 == DRAWING.replace("<tspan>규제</tspan>", "<tspan>규정</tspan>")


def test_a_drawings_part_is_moved_and_coloured_and_nothing_is_put_into_it():
    k, e = _el(DRAWING, "rect", "")
    out, did, sel = htmldoc.set_props(DRAWING, k, e.key, {"translate": "12px -4px", "fill": "#FF782C"})
    assert out == DRAWING.replace('height="50"/>', 'height="50" style="translate: 12px -4px; fill: #FF782C"/>')
    assert sel == k
    kg, eg = _el(DRAWING, "g", "감독")
    with pytest.raises(htmldoc.DocError):  # (a group's colour would not reach the parts that have their own)
        htmldoc.set_props(DRAWING, kg, eg.key, {"fill": "#ff0000"})
    with pytest.raises(htmldoc.DocError):
        htmldoc.insert_after(DRAWING, k, e.key, "p")
    ks, es = _el(DRAWING, "svg", "누적")
    out2, _, _ = htmldoc.insert_after(DRAWING, ks, es.key, "p")  # after the drawing itself: as before
    assert "</svg><p>" in out2.replace("\n", "")


# ── spellings at the edges: what a review of the engine found (2026-12-15) ──
def _nth(src: str, tag: str, nth: int = 0):
    found = [(k, e) for k, e in enumerate(htmldoc.elements(src)) if e.tag == tag]
    return found[nth]


def test_changing_one_declaration_does_not_respell_the_others():
    tag = "<p style=\"font-family: 'Noto Sans KR', sans-serif; color: red\">"
    assert htmldoc.set_style(tag, {"color": "#00f"}) == (
        "<p style=\"font-family: 'Noto Sans KR', sans-serif; color: #00f\">"
    )
    src = f"<body>{tag}글</p></body>"
    k, e = _nth(src, "p")
    out, _, _ = htmldoc.set_props(src, k, e.key, {"translate": "10px 5px"})
    assert out == src.replace("color: red", "color: red; translate: 10px 5px")
    # a value that needs it is still escaped, and a quote inside stays inside
    assert htmldoc.set_attr('<img src="a.png">', "alt", 'a "b" & <c>') == (
        '<img src="a.png" alt="a &quot;b&quot; &amp; &lt;c&gt;">'
    )


def test_rows_and_cells_without_end_tags_are_rows_of_their_own():
    src = "<body><table>\n<tr><td>a<td>b\n<tr><td>c<td>d\n</table></body>"
    nodes = htmldoc.parse(src)
    rows = [n for n in nodes if n.tag == "tr"]
    table = next(i for i, n in enumerate(nodes) if n.tag == "table")
    assert [r.parent for r in rows] == [table, table]  # the second row is not inside the first
    k, e = _nth(src, "td")  # the cell 'a'
    out, _, _ = htmldoc.table_op(src, k, e.key, "row_del")
    assert out == "<body><table>\n<tr><td>c<td>d\n</table></body>"
    # a body after rows that were left open closes them too
    nodes = htmldoc.parse("<table><thead><tr><th>h<tbody><tr><td>x</table>")
    assert [n.tag for n in nodes if n.parent == 0] == ["thead", "tbody"]


def test_a_letter_the_source_spelled_as_an_entity_does_not_break_the_other_entities():
    old = "m&#97;il"
    assert htmldoc.clean_fragment("mail a &amp; b", old) == "m&#97;il &#97; &amp; b"
    assert htmldoc.clean_fragment("x; &nbsp;y", "x&#59;") == "x&#59; &nbsp;y"


def test_typing_keeps_the_blocks_own_spelling_of_a_line_break():
    old = "one<br />two<br />three"
    assert htmldoc.clean_fragment("one<br>two<br>three!", old) == "one<br />two<br />three!"
    assert htmldoc.clean_fragment("one<br>two<div>new line</div>", "one<br/>two") == "one<br/>two<br/>new line"
    assert htmldoc.clean_fragment("a<br>b", "a") == "a<br>b"  # none in the block: the plain spelling


def test_the_html_tab_keeps_crlf_when_a_line_is_added_at_the_end_and_leaves_a_lone_cr_alone():
    src = "<p>a</p>\r\n<p>b</p>"
    out, said = htmldoc.apply_source(src, "<p>a</p>\n<p>b</p>\n<p>c</p>")
    assert out == "<p>a</p>\r\n<p>b</p>\r\n<p>c</p>" and said == ["2줄 뒤에 1줄 넣음"]
    old_mac = "<p>a</p>\r<p>b</p>\n<p>c</p>"
    assert htmldoc.apply_source(old_mac, "<p>a</p>\n<p>b</p>\n<p>c</p>") == (old_mac, [])
    out, _ = htmldoc.apply_source(old_mac, "<p>a</p>\n<p>B</p>\n<p>c</p>")
    assert out == "<p>a</p>\r<p>B</p>\n<p>c</p>"


def test_attributes_are_read_in_any_case_quoted_or_not_and_never_from_inside_another_value():
    deck = '<body><DIV CLASS="slide">1</DIV><div class=slide id=two>2</div><div CLASS="nav">n</div></body>'
    assert [deck[u.start : u.start + 4].lower() for u in htmldoc.units(deck)] == ["<div", "<div"]
    assert len(htmldoc.units(deck)) == 2  # the nav is not a slide
    assert "#two" in htmldoc.outline(deck)
    src = '<body><img alt="old src=x.png shown" src="a.png"></body>'
    k, e = _nth(src, "img")
    out, did = htmldoc.set_image_src(src, k, e.key, "new.png")
    assert out == '<body><img alt="old src=x.png shown" src="new.png"></body>' and "old src=x.png shown" in did
    src = "<body><img SRC='a.png' alt=x></body>"
    k, e = _nth(src, "img")
    assert htmldoc.set_image_src(src, k, e.key, "n.png")[0] == '<body><img SRC="n.png" alt=x></body>'
    assert "app.js" in htmldoc.outline("<html><body><script src=app.js></script><p>x</p></body></html>")


def test_a_line_longer_than_one_read_shows_its_head_and_the_way_on():
    src = "<html><body>\n<p>" + "가나다라 " * 12000 + "</p>\n<p>끝</p></body></html>"
    text = htmldoc.read_lines(src, 2)
    assert text.startswith("2| <p>가나다라 ") and len(text) <= htmldoc.READ_MAX + 200
    assert "start=3" in text and "html_search" in text
    assert htmldoc.read_lines(src, 3).startswith("3| <p>끝</p>")


def test_what_is_read_from_a_source_is_kept_and_a_changed_source_is_read_anew():
    a = "<body><p>하나</p><p>둘</p></body>"
    assert htmldoc.parse(a) is htmldoc.parse("".join([a[:5], a[5:]]))  # the same text, another object
    k, e = _nth(a, "p")
    out, w = htmldoc.patch_block(a, k, e.key, "하나!")
    assert out == "<body><p>하나!</p><p>둘</p></body>" and w.key == htmldoc.elements(out)[k].key
    assert [x.tag for x in htmldoc.elements(a)] == ["p", "p"] and htmldoc.elements(a)[k].key == e.key
    got = htmldoc.elements(a)
    got.clear()  # a caller's list is its own
    assert len(htmldoc.elements(a)) == 2
