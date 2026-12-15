"""A page packed into one file that unpacks itself ("standalone HTML").

Such a file is a shell: a loader script, the page's pictures and fonts (base64, some gzipped, each under a uuid) and
the page itself as one JSON string. Opened in a browser, the loader puts the files where the page names their uuids
and replaces the whole document with the page. Edited as it is, nothing on the screen is in the source: the elements
shown are not in the file until the loader has run.

    <script type="__bundler/manifest">   {"<uuid>": {"mime": …, "compressed": true|false, "data": "<base64>"}, …}
    <script type="__bundler/template">   "<!DOCTYPE html><html>…<img src=\\"<uuid>\\">…"
    <script type="__bundler/ext_resources">  [{"id": …, "uuid": …}]  (what scripts find in window.__resources)
    <script type="__bundler/page_order">     [uuids of pages shown in frames]

So the editor takes the page out (`unpack`) and edits that; its files are kept beside it under their uuids, which are
then plain relative addresses in the preview. The download puts the page back into the shell it came in (`fold`):
only that string changes, and it is written the way it was, so an unedited page gives the very same file.
"""

import base64
import binascii
import json
import re
import zlib
from dataclasses import dataclass

UNPACKED_MAX = 300 * 1024 * 1024
UUID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}")
_MIME = re.compile(r"[\w.+-]+/[\w.+-]+")
_SCRIPT = re.compile(r"<script\b[^>]*>", re.I)
_SRC = re.compile(r"""\ssrc\s*=\s*["']?([^"'\s>]+)""", re.I)
_TYPE = re.compile(r"""\stype\s*=\s*["']?([^"'\s>]+)""", re.I)
_COMMENTED_SCRIPT = re.compile(r"<!--(?:(?!-->)[\s\S])*?<script", re.I)


class TooBig(ValueError):
    pass


@dataclass(frozen=True)
class Bundle:
    page: str  # the page itself, as the shell holds it (its files named by uuid)
    parts: dict[str, tuple[str, bytes]]  # uuid → (MIME type, content)
    resources: dict[str, str]  # the name a script asks window.__resources for → uuid

    def meta(self) -> dict:
        """What the document's record keeps of it (the contents are files of their own)."""
        return {"parts": {uuid: mime for uuid, (mime, _) in self.parts.items()}, "resources": self.resources}


def _block(shell: str, name: str) -> tuple[int, int] | None:
    """Where the JSON of the shell's first <script type="__bundler/name"> begins and ends."""
    start = re.search(rf"""<script\b[^>]*\stype\s*=\s*["']?__bundler/{name}["']?[^>]*>""", shell, re.I)
    if not start:
        return None
    end = re.compile(r"</script", re.I).search(shell, start.end())
    return (start.end(), end.start()) if end else None


def _json(shell: str, name: str, empty):
    at = _block(shell, name)
    return json.loads(shell[at[0] : at[1]]) if at else empty


def packed(shell: str) -> bool:
    """Is this such a file (whether or not its page can be taken out)?"""
    return "__bundler/template" in shell and bool(_block(shell, "template") and _block(shell, "manifest"))


def _content(entry: dict, room: int) -> bytes:
    try:
        data = base64.b64decode(entry["data"])
        if entry.get("compressed"):
            unzip = zlib.decompressobj(wbits=31)
            data = unzip.decompress(data, room + 1)
    except (binascii.Error, zlib.error, ValueError):
        return b""  # (what the loader does with a file it cannot read)
    if len(data) > room:
        raise TooBig
    return data


def unpack(shell: str) -> Bundle | None:
    """The page in the shell and its files. None when this is no such file, or one whose page would not run when it is
    opened by itself: pages in frames that the loader makes, and scripts it compiles or loads as modules."""
    if not packed(shell):
        return None
    try:
        page, manifest = _json(shell, "template", None), _json(shell, "manifest", None)
        named, frames = _json(shell, "ext_resources", []), _json(shell, "page_order", [])
        if not isinstance(page, str) or not isinstance(manifest, dict) or frames:
            return None
        page.encode("utf-8")  # (half a character in the string: it could not be kept)
        if not all(UUID.fullmatch(uuid) and isinstance(e["data"], str) for uuid, e in manifest.items()):
            return None
        resources = {str(r["id"]): r["uuid"] for r in named if r["uuid"] in manifest}
    except (ValueError, KeyError, TypeError, AttributeError):
        return None
    for tag in _SCRIPT.findall(page):
        src, kind = _SRC.search(tag), _TYPE.search(tag)
        if src and src[1] in manifest and kind and kind[1].lower() in ("module", "text/babel", "text/jsx"):
            return None
    parts, room = {}, UNPACKED_MAX
    for uuid, entry in manifest.items():
        data = _content(entry, room)
        room -= len(data)
        mime = str(entry.get("mime") or "")
        parts[uuid] = (mime if _MIME.fullmatch(mime) else "application/octet-stream", data)
    return Bundle(page, parts, resources)


def _written(page: str, ascii_only: bool, close: str) -> str:
    return json.dumps(page, ensure_ascii=ascii_only).replace("</", close)


def fold(shell: str, page: str) -> str:
    """The shell with this page in it. The string is escaped the way the shell's own was (found by writing the old
    page again), so that only what was edited differs."""
    at = _block(shell, "template")
    if at is None:
        raise ValueError("no page in this shell")
    raw = shell[at[0] : at[1]]
    old = json.loads(raw)
    if old == page:
        return shell
    body = raw.strip()
    ways = [(a, c) for a in (False, True) for c in ("<\\/", "<\\u002F", "<\\u002f", "\\u003C/", "\\u003c/")]
    way = next((w for w in ways if _written(old, *w) == body), ways[0])
    new = _written(page, *way)
    if _COMMENTED_SCRIPT.search(new):  # in a <script>, "<!-- … <script" would hide the tag that closes it
        new = new.replace("<!--", "<\\u0021--")
    lead = raw[: len(raw) - len(raw.lstrip())]
    return shell[: at[0]] + lead + new + raw[len(raw.rstrip()) :] + shell[at[1] :]
