"""Uploads in, downloads out. What comes back has the form of what went in: a .html gives a .html (in its own
encoding), a .zip gives a .zip (its entries as uploaded, the document replaced by the current version). A page packed
into a file that unpacks itself (bundle.py) is taken out to be edited and goes back into that file."""

import base64
import hashlib
import html
import io
import posixpath
import re
import zipfile
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import quote, unquote, urlsplit

from html_ppt_editor import bundle, textcodec
from html_ppt_editor.bundle import Bundle

HTML_MAX = 60 * 1024 * 1024
ZIP_MAX = 100 * 1024 * 1024
ZIP_ENTRIES_MAX = 3000
ZIP_UNPACKED_MAX = 300 * 1024 * 1024
IMAGE_MAX = 8 * 1024 * 1024
HTML_EXT = (".html", ".htm", ".xhtml")
# files people take for an HTML document, and how to get one
_INSTEAD = {
    (".mht", ".mhtml"): "웹 보관 파일(.mht·.mhtml)은 열 수 없습니다 — 브라우저에서 연 뒤 '웹페이지, 전체'로 저장해 HTML 과 그 폴더를 zip 으로 묶어 올려 주세요.",
    (".ppt", ".pptx", ".key", ".odp"): "PPT 파일은 열 수 없습니다 — 이 편집기는 HTML 로 된 슬라이드를 고칩니다.",
    (".pdf", ".doc", ".docx", ".hwp", ".hwpx"): "이 형식은 열 수 없습니다 — HTML 파일(.html)이나 그것을 담은 .zip 을 올려 주세요.",
    (".rar", ".7z", ".tar", ".gz", ".tgz"): "압축은 .zip 만 열 수 있습니다 — zip 으로 다시 묶어 올려 주세요.",
}
_LOOKS_HTML = re.compile(
    r"<\s*(?:!doctype|html|head|body|meta|title|div|section|article|p|h[1-6]|table|ul|ol|span|main|svg|style|script|img|a)\b",
    re.I,
)
_SKIP = re.compile(r"(^|/)(__MACOSX/|\.DS_Store$|Thumbs\.db$)")


class UploadError(Exception):
    """Why an upload was refused, in one line for the person."""


@dataclass(frozen=True)
class Upload:
    name: str  # the file name as uploaded
    kind: str  # "html" | "zip"
    main: str  # the document: the file name, or its path inside the zip
    encoding: str
    bom: bool
    text: str
    original: bytes
    files: dict[str, bytes] | None  # zip entries by path (the document included); None for a .html
    bundle: Bundle | None = None  # the document was packed in a shell: text is the page in it


def _zip_name(info: zipfile.ZipInfo) -> str:
    """Entry names of zips made on Korean Windows are CP949 bytes that Python reads as CP437 (no UTF-8 flag)."""
    name = info.filename
    if not info.flag_bits & 0x800:
        try:
            name = name.encode("cp437").decode("cp949")
        except (UnicodeEncodeError, UnicodeDecodeError):
            pass
    return name


def _safe_path(name: str) -> str | None:
    if name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        return None
    parts = name.replace("\\", "/").split("/")
    if any(p in ("..",) for p in parts):
        return None
    clean = posixpath.normpath("/".join(p for p in parts if p not in ("", ".")))
    return None if clean in (".", "") else clean


def _decode_html(data: bytes, label: str) -> textcodec.Decoded:
    decoded = textcodec.decode(data)
    head = decoded.text[:65536]
    if "\x00" in head or not _LOOKS_HTML.search(head):
        raise UploadError(f"{label} 은(는) HTML 로 보이지 않습니다 — 태그가 없습니다.")
    return decoded


def _unpack(text: str) -> tuple[str, Bundle | None]:
    """The text to edit: the page inside, when the document is a shell that unpacks it."""
    try:
        found = bundle.unpack(text)
    except bundle.TooBig as e:
        raise UploadError(f"묶음을 풀면 너무 큽니다({bundle.UNPACKED_MAX // 1048576}MB 까지).") from e
    return (found.page, found) if found else (text, None)


def read_upload(filename: str, data: bytes) -> Upload:
    name = Path((filename or "").replace("\\", "/")).name or "document.html"
    if not data:
        raise UploadError("빈 파일입니다.")
    for kinds, why in _INSTEAD.items():
        if name.lower().endswith(kinds):
            raise UploadError(why)
    is_zip = name.lower().endswith(".zip") or data[:4] == b"PK\x03\x04"
    if is_zip:
        return _read_zip(name, data)
    if not name.lower().endswith(HTML_EXT):
        raise UploadError("HTML 파일(.html·.htm)이나 그것을 담은 .zip 만 올릴 수 있습니다.")
    if len(data) > HTML_MAX:
        raise UploadError(f"파일이 너무 큽니다({len(data) / 1048576:.1f}MB — {HTML_MAX // 1048576}MB 까지).")
    decoded = _decode_html(data, name)
    text, inside = _unpack(decoded.text)
    return Upload(name, "html", name, decoded.encoding, decoded.bom, text, data, None, inside)


def _read_zip(name: str, data: bytes) -> Upload:
    if len(data) > ZIP_MAX:
        raise UploadError(f"zip 이 너무 큽니다({len(data) / 1048576:.1f}MB — {ZIP_MAX // 1048576}MB 까지).")
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except zipfile.BadZipFile as e:
        raise UploadError("zip 파일을 열 수 없습니다.") from e
    infos = [i for i in archive.infolist() if not i.is_dir()]
    if len(infos) > ZIP_ENTRIES_MAX:
        raise UploadError(f"zip 안의 파일이 너무 많습니다({len(infos)}개 — {ZIP_ENTRIES_MAX}개까지).")
    if sum(i.file_size for i in infos) > ZIP_UNPACKED_MAX:
        raise UploadError(f"zip 을 풀면 너무 큽니다({ZIP_UNPACKED_MAX // 1048576}MB 까지).")
    files: dict[str, bytes] = {}
    for info in infos:
        if info.flag_bits & 0x1:
            raise UploadError("암호가 걸린 zip 은 열 수 없습니다.")
        raw = _zip_name(info)
        if _SKIP.search(raw):
            continue
        path = _safe_path(raw)
        if path is None:
            raise UploadError(f"zip 안의 경로가 올바르지 않습니다: {raw[:80]}")
        files[path] = archive.read(info)
    pages = html_pages(files)
    if not pages:
        raise UploadError("zip 안에 HTML 파일(.html·.htm)이 없습니다.")
    # the document: index.html nearest the top, else the HTML nearest the top (then by name)
    main = min(
        pages,
        key=lambda p: (p.count("/"), posixpath.basename(p).lower() not in ("index.html", "index.htm"), pages.index(p)),
    )
    page = read_page(main, files[main])
    return Upload(name, "zip", main, page.encoding, page.bom, page.text, data, files, page.bundle)


def _by_number(path: str) -> list:
    """slide2 before slide10."""
    return [int(t) if t.isdigit() else t.lower() for t in re.split(r"(\d+)", path)]


def html_pages(paths) -> list[str]:
    """The HTML files among these, in the order a person would list them."""
    return sorted((p for p in paths if p.lower().endswith(HTML_EXT)), key=_by_number)


def read_page(path: str, data: bytes) -> Upload:
    """One HTML file of a zip, as it is edited."""
    decoded = _decode_html(data, path)
    text, inside = _unpack(decoded.text)
    return Upload(path, "zip", path, decoded.encoding, decoded.bom, text, b"", None, inside)


# ── references to files the document needs ───────────────────────────
_ASSET_ATTR = re.compile(
    r"""<(img|script|source|video|audio|link|input|embed|track|iframe)\b[^>]*?\s(src|href|poster)\s*=\s*(["'])(.*?)\3""",
    re.I | re.S,
)
_SRCSET = re.compile(r"""\ssrcset\s*=\s*(["'])(.*?)\1""", re.I | re.S)
_CSS_URL = re.compile(r"""url\(\s*(["']?)([^"')]+)\1\s*\)""", re.I)
_LINK_REL = re.compile(r"""\srel\s*=\s*["']?([^"'>]+)""", re.I)
_ABSOLUTE = re.compile(r"^(?:[a-z][a-z0-9+.-]*:|//|#)", re.I)


def _relative(ref: str) -> str | None:
    ref = ref.strip()
    if not ref or _ABSOLUTE.match(ref):
        return None
    return unquote(urlsplit(ref).path) or None


_SCRIPT_BODY = re.compile(r"(<script\b[^>]*>)[\s\S]*?(</script\s*>)", re.I)
_COMMENT = re.compile(r"<!--[\s\S]*?-->")
_STYLE_BLOCK = re.compile(r"<style\b[^>]*>([\s\S]*?)</style\s*>", re.I)
_STYLE_ATTR = re.compile(r"""\sstyle\s*=\s*(["'])(.*?)\1""", re.I | re.S)
_CSS_COMMENT = re.compile(r"/\*[\s\S]*?\*/")


def asset_refs(text: str) -> set[str]:
    """Relative addresses the document loads (pictures, scripts, styles, fonts, media) — not links to other pages,
    and not what is only written inside a script or a comment."""
    found: set[str] = set()
    text = _COMMENT.sub(" ", _SCRIPT_BODY.sub(r"\1\2", text))
    styles = [m.group(1) for m in _STYLE_BLOCK.finditer(text)]
    text = _STYLE_BLOCK.sub(" ", text)
    styles += [html.unescape(m.group(2)) for m in _STYLE_ATTR.finditer(text)]
    for m in _ASSET_ATTR.finditer(text):
        tag, attr = m.group(1).lower(), m.group(2).lower()
        if tag == "link":
            rel = _LINK_REL.search(m.group(0))
            if not rel or not re.search(r"stylesheet|icon|preload|manifest", rel.group(1), re.I):
                continue
        if attr == "href" and tag != "link":
            continue
        ref = _relative(m.group(4))
        if ref:
            found.add(ref)
    for m in _SRCSET.finditer(text):
        for part in m.group(2).split(","):
            ref = _relative(part.strip().split(" ")[0])
            if ref:
                found.add(ref)
    for css in styles:
        for m in _CSS_URL.finditer(_CSS_COMMENT.sub(" ", css)):
            ref = _relative(m.group(2))
            if ref:
                found.add(ref)
    return found


def missing_assets(text: str, main: str, files: set[str] | None) -> list[str]:
    """Relative files the document loads that are not there (for a single .html: all of them), as written in it."""
    base = posixpath.dirname(main)
    missing = []
    for ref in sorted(asset_refs(text)):
        path = posixpath.normpath(posixpath.join(base, ref))
        if files is None or path.startswith("../") or path == ".." or path not in files:
            missing.append(ref)
    return missing


# ── pictures a person puts in ────────────────────────────────────────
_IMAGE_KINDS = (
    (b"\x89PNG\r\n\x1a\n", "png", "image/png"),
    (b"\xff\xd8\xff", "jpg", "image/jpeg"),
    (b"GIF87a", "gif", "image/gif"),
    (b"GIF89a", "gif", "image/gif"),
)


def image_kind(data: bytes) -> tuple[str, str] | None:
    """(extension, MIME type) from the bytes themselves — PNG, JPEG, GIF, WebP. None for anything else."""
    for magic, ext, mime in _IMAGE_KINDS:
        if data.startswith(magic):
            return ext, mime
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp", "image/webp"
    return None


def image_address(meta: dict, data: bytes) -> tuple[str, str | None]:
    """The address the document will use for a new picture, and where its file goes (None for a single .html).
    In a .zip the picture is a file next to the document (img/up-<hash>.<ext>, relative); in a single .html it is a
    data: URI (a single file has nowhere else to keep it). Nothing is written here: the caller writes the file only
    once the document has taken the new address."""
    if not data:
        raise UploadError("빈 그림입니다.")
    if len(data) > IMAGE_MAX:
        raise UploadError(f"그림이 너무 큽니다({IMAGE_MAX // 1048576}MB 까지).")
    kind = image_kind(data)
    if kind is None:
        raise UploadError("PNG·JPEG·GIF·WebP 그림만 넣을 수 있습니다.")
    ext, mime = kind
    if meta["kind"] != "zip":
        return f"data:{mime};base64," + base64.b64encode(data).decode("ascii"), None
    rel = f"img/up-{hashlib.sha256(data).hexdigest()[:16]}.{ext}"
    return rel, posixpath.join(posixpath.dirname(meta["main"]), rel)


_UPLOADED = re.compile(r"(?:^|/)img/up-[0-9a-f]{16}\.(?:png|jpg|gif|webp)$")


# ── download ─────────────────────────────────────────────────────────
def download(
    meta: dict, text: str, files_dir: Path, others: dict[str, tuple[dict, str]] | None = None
) -> tuple[str, str, bytes]:
    """(file name, media type, bytes) of the current version, in the form it was uploaded. others: the other pages of
    a zip that have been opened, path → (their record, their current text)."""
    if meta["kind"] != "zip":
        return meta["name"], "text/html", page_bytes(meta, text, files_dir.parent / "original.bin")
    pages = {meta["main"]: (meta, text)} | (others or {})
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        for path, (page, page_text) in pages.items():
            archive.writestr(path, page_bytes(page, page_text, files_dir / path))
        for path in sorted(p for p in files_dir.rglob("*") if p.is_file()):
            rel = path.relative_to(files_dir).as_posix()
            if rel in pages:
                continue
            if _UPLOADED.search(rel) and not any(
                posixpath.relpath(rel, posixpath.dirname(p) or ".") in t for p, (_, t) in pages.items()
            ):
                continue  # a picture put in by hand that this version does not use (undone, or replaced again)
            archive.write(path, rel)
    return meta["name"], "application/zip", out.getvalue()


def page_bytes(meta: dict, text: str, shell: Path) -> bytes:
    """A page as the file it came in (shell: that file, as uploaded)."""
    if meta.get("bundle"):  # back into the shell that unpacks it
        text = bundle.fold(textcodec.decode(shell.read_bytes()).text, text)
    return textcodec.encode(text, meta["encoding"], meta["bom"])


def content_disposition(name: str) -> str:
    """attachment; with an ASCII fallback and the real (Korean) name as RFC 5987 filename*."""
    fallback = re.sub(r"[^A-Za-z0-9._-]", "_", name) or "document"
    return f"attachment; filename=\"{fallback}\"; filename*=UTF-8''{quote(name)}"
