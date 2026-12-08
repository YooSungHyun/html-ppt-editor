import codecs

import pytest

from html_ppt_editor import textcodec

KOREAN = "<p>안녕하세요, 카드뉴스 첫 장입니다. 똠방각하 뷁</p>"  # 똠·뷁 are CP949-only (not in strict EUC-KR)


def _page(body: str, head: str = "", title: str = "제목") -> str:
    return f"<!DOCTYPE html>\r\n<html><head>{head}<title>{title}</title></head>\r\n<body>{body}</body></html>\r\n"


@pytest.mark.parametrize(
    "data, encoding, bom",
    [
        (_page(KOREAN).encode("utf-8"), "utf-8", False),
        (codecs.BOM_UTF8 + _page(KOREAN).encode("utf-8"), "utf-8", True),
        (codecs.BOM_UTF16_LE + _page(KOREAN).encode("utf-16-le"), "utf-16-le", True),
        (_page(KOREAN).encode("cp949"), "cp949", False),  # no declaration at all
        (_page("<p>한글</p>", '<meta charset="euc-kr">').encode("euc_kr"), "euc_kr", False),
        (
            _page(
                "<p>café</p>",
                '<meta http-equiv="Content-Type" content="text/html; charset=iso-8859-1">',
                "menu",
            ).encode("latin-1"),
            "iso8859-1",
            False,
        ),
    ],
)
def test_round_trip_is_byte_exact(data, encoding, bom):
    got = textcodec.decode(data)
    assert (got.encoding, got.bom) == (encoding, bom)
    assert "\r\n" in got.text  # line endings kept as they are
    assert textcodec.encode(got.text, got.encoding, got.bom) == data


def test_declared_euc_kr_with_cp949_only_characters_falls_back_to_cp949():
    data = _page(KOREAN, '<meta charset="euc-kr">').encode("cp949")
    got = textcodec.decode(data)
    assert got.encoding == "cp949"
    assert "똠방각하" in got.text
    assert textcodec.encode(got.text, got.encoding) == data


def test_bytes_that_fit_no_text_encoding_still_round_trip():
    data = b"<p>\x80\x81\xfe\xff</p>"
    got = textcodec.decode(data)
    assert textcodec.encode(got.text, got.encoding, got.bom) == data


def test_a_character_the_encoding_cannot_hold_becomes_a_numeric_reference():
    got = textcodec.decode(_page("<p>한글</p>").encode("cp949"))
    out = textcodec.encode(got.text.replace("한글", "한글 😀"), got.encoding)
    assert b"&#128512;" in out
    assert textcodec.decode(out).text.count("한글") == 1


def test_label():
    assert textcodec.label("utf-8", True) == "UTF-8 (BOM)"
    assert textcodec.label("cp949") == "CP949"
