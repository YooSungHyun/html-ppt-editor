"""Bytes of an uploaded HTML file <-> text, and back to the same bytes.

The editor works on text, but a download of an unedited document must be the
very bytes that were uploaded. So decoding remembers how the bytes were
written (encoding and byte-order mark), and encoding writes the text back the
same way. Line endings are never touched: ``bytes.decode`` keeps CR/LF as they
are, and every file the editor writes is written as bytes.

Detection order: a byte-order mark, then strict UTF-8, then the charset the
document declares in its first bytes, then CP949 (a superset of EUC-KR, which
Korean pages without a declaration usually are), then Latin-1 (decodes any
bytes and round-trips them exactly, even if the text looks wrong).
"""

import codecs
import re
from dataclasses import dataclass

_BOMS = (
    (codecs.BOM_UTF8, "utf-8"),
    (codecs.BOM_UTF16_LE, "utf-16-le"),
    (codecs.BOM_UTF16_BE, "utf-16-be"),
)
_DECLARED = re.compile(rb"""<meta[^>]+charset\s*=\s*["']?\s*([A-Za-z0-9._:-]+)""", re.I)
_SNIFF_BYTES = 4096


@dataclass(frozen=True)
class Decoded:
    text: str
    encoding: str  # a Python codec name
    bom: bool  # the bytes began with a byte-order mark


def _strict(data: bytes, encoding: str) -> str | None:
    try:
        return data.decode(encoding)
    except (UnicodeDecodeError, LookupError):
        return None


def declared_charset(data: bytes) -> str | None:
    """The charset a document declares in a <meta> near its start, as a Python codec name (None if absent or unknown)."""
    found = _DECLARED.search(data[:_SNIFF_BYTES])
    if not found:
        return None
    try:
        return codecs.lookup(found.group(1).decode("ascii")).name
    except LookupError:
        return None


def decode(data: bytes) -> Decoded:
    for mark, encoding in _BOMS:
        if data.startswith(mark):
            text = _strict(data[len(mark) :], encoding)
            if text is not None:
                return Decoded(text, encoding, True)
    text = _strict(data, "utf-8")
    if text is not None:
        return Decoded(text, "utf-8", False)
    declared = declared_charset(data)
    if declared and declared != "utf-8":
        text = _strict(data, declared)
        if text is not None:
            return Decoded(text, declared, False)
    text = _strict(data, "cp949")
    if text is not None:
        return Decoded(text, "cp949", False)
    return Decoded(data.decode("latin-1"), "latin-1", False)


def encode(text: str, encoding: str, bom: bool = False) -> bytes:
    """Text -> bytes the way the upload was written. A character the encoding cannot hold
    (an emoji added to an EUC-KR page) is written as an HTML numeric reference, which browsers show correctly."""
    data = text.encode(encoding, errors="xmlcharrefreplace")
    if bom:
        mark = next(m for m, name in _BOMS if name == encoding)
        data = mark + data
    return data


def label(encoding: str, bom: bool = False) -> str:
    """A short name for the screen: UTF-8, UTF-8 (BOM), CP949 ..."""
    name = {"utf-8": "UTF-8", "cp949": "CP949", "euc_kr": "EUC-KR", "latin-1": "Latin-1"}.get(
        encoding, encoding.upper()
    )
    return f"{name} (BOM)" if bom else name
