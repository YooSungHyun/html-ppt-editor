import io
import zipfile
from pathlib import Path

import pytest

from html_ppt_editor import files
from html_ppt_editor.files import UploadError

FIX = Path(__file__).parent / "fixtures"
CARD = (FIX / "cardnews.html").read_bytes()
PNG = b"\x89PNG\r\n\x1a\n" + b"\x00" * 40


def _zip(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as z:
        for name, data in entries.items():
            z.writestr(name, data)
    return out.getvalue()


def test_html_upload_and_unedited_download_are_the_same_bytes(tmp_path):
    for data in (CARD, "<html><body><p>한글 페이지</p></body></html>\r\n".encode("cp949")):
        up = files.read_upload("카드.html", data)
        assert up.kind == "html" and up.main == "카드.html" and up.files is None
        meta = {"kind": "html", "name": up.name, "main": up.main, "encoding": up.encoding, "bom": up.bom}
        name, mime, out = files.download(meta, up.text, tmp_path)
        assert (name, mime, out) == ("카드.html", "text/html", data)


@pytest.mark.parametrize(
    "name, data, why",
    [
        ("a.html", b"", "빈 파일"),
        ("notes.txt", b"<p>hi</p>", "올릴 수 있습니다"),
        ("저장한 페이지.mhtml", b"MIME-Version: 1.0", "웹페이지, 전체"),
        ("발표.pptx", b"PK\x03\x04", "PPT"),
        ("pic.html", PNG + b"\x00" * 100, "HTML 로 보이지 않습니다"),
        ("plain.html", "그냥 글입니다. 태그가 없어요.".encode(), "HTML 로 보이지 않습니다"),
        ("x.zip", b"PK\x03\x04 not really a zip", "열 수 없습니다"),
        ("x.zip", _zip({"readme.txt": b"hi", "a.png": PNG}), "zip 안에 HTML 파일"),
        ("x.zip", _zip({"../evil.html": b"<p>x</p>"}), "경로가 올바르지 않습니다"),
        ("x.zip", _zip({"/etc/evil.html": b"<p>x</p>"}), "경로가 올바르지 않습니다"),
    ],
)
def test_bad_uploads_are_refused_with_a_reason(name, data, why):
    with pytest.raises(UploadError, match=why):
        files.read_upload(name, data)


def test_too_big_is_refused(monkeypatch):
    monkeypatch.setattr(files, "HTML_MAX", 100)
    with pytest.raises(UploadError, match="너무 큽니다"):
        files.read_upload("a.html", b"<p>" + b"x" * 200 + b"</p>")


def test_zip_upload_picks_the_document_and_download_gives_back_a_zip(tmp_path):
    entries = {
        "deck/index.html": b"<html><body><img src='img/a.png'><img src='../assets/logo.png'></body></html>",
        "deck/other.html": b"<p>second page</p>",
        "deck/img/a.png": PNG,
        "assets/logo.png": PNG + b"logo",
        "__MACOSX/._junk": b"junk",
    }
    up = files.read_upload("묶음.zip", _zip(entries))
    assert up.kind == "zip" and up.main == "deck/index.html"
    assert set(up.files) == {"deck/index.html", "deck/other.html", "deck/img/a.png", "assets/logo.png"}
    assert files.missing_assets(up.text, up.main, set(up.files)) == []
    for rel, data in up.files.items():
        (tmp_path / rel).parent.mkdir(parents=True, exist_ok=True)
        (tmp_path / rel).write_bytes(data)
    meta = {"kind": "zip", "name": up.name, "main": up.main, "encoding": up.encoding, "bom": up.bom}
    edited = up.text.replace("<body>", "<body><h1>새 제목</h1>")
    name, mime, out = files.download(meta, edited, tmp_path)
    assert name == "묶음.zip" and mime == "application/zip"
    got = zipfile.ZipFile(io.BytesIO(out))
    assert sorted(got.namelist()) == sorted(up.files)
    assert got.read("deck/index.html").decode() == edited
    assert (
        got.read("assets/logo.png") == PNG + b"logo" and got.read("deck/other.html") == b"<p>second page</p>"
    )


def test_zip_with_several_pages_prefers_index_nearest_the_top():
    up = files.read_upload(
        "x.zip", _zip({"b/index.html": b"<p>b</p>", "a.html": b"<p>a</p>", "index.htm": b"<p>i</p>"})
    )
    assert up.main == "index.htm"


def test_korean_zip_names_without_the_utf8_flag_are_read_as_cp949():
    info = zipfile.ZipInfo("x")
    info.filename = "카드뉴스/표지.html".encode("cp949").decode("cp437")
    info.flag_bits = 0
    assert files._zip_name(info) == "카드뉴스/표지.html"


def test_missing_assets_of_a_single_html_and_outside_the_zip():
    text = CARD.decode()
    assert files.missing_assets(text, "cardnews.html", None) == ["img/night.jpg"]
    page = (
        '<link rel="stylesheet" href="css/a.css"><link rel="canonical" href="other.html">'
        '<a href="page2.html">next</a><img src="https://example.com/x.png"><img src="#x">'
        '<img srcset="img/s1.png 1x, img/s2.png 2x"><div style="background:url(\'bg.jpg\')"></div>'
        '<script src="//cdn.example.com/a.js"></script><img src="../up.png"><img src="data:image/png;base64,AAAA">'
    )
    assert files.missing_assets(page, "index.html", {"css/a.css", "img/s1.png"}) == [
        "../up.png",
        "bg.jpg",
        "img/s2.png",
    ]


def test_image_address_data_uri_for_html_and_a_file_path_for_zip():
    address, path = files.image_address({"kind": "html", "main": "a.html"}, PNG)
    assert address.startswith("data:image/png;base64,iVBOR") and path is None
    address, path = files.image_address({"kind": "zip", "main": "deck/index.html"}, PNG)
    assert address.startswith("img/up-") and address.endswith(".png") and path == "deck/" + address
    with pytest.raises(UploadError, match="PNG"):
        files.image_address({"kind": "zip", "main": "deck/index.html"}, b"<svg></svg>")


def test_content_disposition_keeps_a_korean_name():
    header = files.content_disposition("카드 뉴스.html")
    assert "filename*=UTF-8''%EC%B9%B4%EB%93%9C%20%EB%89%B4%EC%8A%A4.html" in header


def test_what_is_only_written_in_a_script_or_a_comment_is_no_asset():
    page = (
        '<style>/* url(old.png) */ .a{background:url("bg.png")}</style>'
        '<script src="app.js"></script><script>/* <img src="컬러" data-dark="흰색"> */ var u = "url(x.png)";</script>'
        '<!-- <img src="commented.png"> --><p style="background-image:url(inline.png)">x</p>'
    )
    assert sorted(files.asset_refs(page)) == ["app.js", "bg.png", "inline.png"]
