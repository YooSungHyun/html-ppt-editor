"""Documents on disk: one folder per uploaded document, under the data folder.

    <data>/docs/<id>/
        meta.json        state: name, how the upload was encoded, versions, head, Claude session, turn, cost, status
        original.bin     the bytes that were uploaded (a .html, or the .zip)
        files/           the zip's entries, as uploaded (only for a zip; pictures swapped in later go here too)
        parts/           the pictures and fonts that were packed in the document, by uuid (only for a bundle.py file)
        versions/<n>.html  every version of the document text, UTF-8 (the download re-encodes it as uploaded); of a zip
                         with several HTML files, the versions of every page that was opened, numbered together
        events.jsonl     the conversation and everything that happened, one JSON object per line
        lock             held while anything is written

Every change to the document, by the person or by Claude, goes through `commit` under the one lock, so
neither overwrites the other; each change that alters the text becomes the next version. Undo moves the
head back one step (one step = one edit by the person, or every edit Claude made in one turn) and keeps the
versions after it for redo, until a new change is made.
"""

import json
import re
import secrets
import shutil
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from datetime import datetime
from pathlib import Path

from html_ppt_editor.bundle import Bundle

try:
    import fcntl
except ImportError:  # Windows
    fcntl = None
    import msvcrt

DOC_ID = re.compile(r"^\d{8}-\d{6}-[0-9a-f]{6}$")
WHAT_MAX = 300
ACTIVE = ("running",)  # a Claude turn is running


class StoreError(Exception):
    """Something the person can be told (one line)."""


class NotFound(StoreError):
    pass


class Busy(StoreError):
    pass


def now() -> str:
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _lock(handle) -> None:
    """Wait for the file's lock. Windows has no flock: there its first byte is locked, and waiting is trying again."""
    if fcntl:
        fcntl.flock(handle, fcntl.LOCK_EX)
        return
    while True:
        handle.seek(0)
        try:
            msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            return
        except OSError:
            time.sleep(0.02)


def _unlock(handle) -> None:
    if fcntl:
        fcntl.flock(handle, fcntl.LOCK_UN)
        return
    handle.seek(0)
    msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def _when_free[T](do: Callable[[], T]) -> T:
    """Windows refuses to replace, read or delete a file at the moment another thread has it open: try for a second."""
    for _ in range(0 if fcntl else 50):
        try:
            return do()
        except PermissionError:
            time.sleep(0.02)
    return do()


def _write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_bytes(data)
    _when_free(lambda: tmp.replace(path))


class Store:
    def __init__(self, root: Path):
        self.root = Path(root)
        self.docs = self.root / "docs"
        self.docs.mkdir(parents=True, exist_ok=True)

    # ── where ──
    def dir(self, doc_id: str) -> Path:
        if not DOC_ID.fullmatch(doc_id or ""):
            raise NotFound("없는 문서입니다.")
        path = self.docs / doc_id
        if not (path / "meta.json").is_file():
            raise NotFound("없는 문서입니다.")
        return path

    def files_dir(self, doc_id: str) -> Path:
        return self.dir(doc_id) / "files"

    def parts_dir(self, doc_id: str) -> Path:
        return self.dir(doc_id) / "parts"

    @contextmanager
    def locked(self, doc_id: str) -> Iterator[None]:
        with open(self.dir(doc_id) / "lock", "a+b") as handle:
            _lock(handle)
            try:
                yield
            finally:
                _unlock(handle)

    # ── meta ──
    def get(self, doc_id: str) -> dict:
        path = self.dir(doc_id) / "meta.json"
        return json.loads(_when_free(lambda: path.read_text(encoding="utf-8")))

    def _save(self, meta: dict) -> dict:
        meta["updated_at"] = now()
        _write(
            self.docs / meta["id"] / "meta.json",
            json.dumps(meta, ensure_ascii=False, indent=1).encode("utf-8"),
        )
        return meta

    def patch(self, doc_id: str, **changes) -> dict:
        with self.locked(doc_id):
            meta = self.get(doc_id)
            meta.update(changes)
            return self._save(meta)

    def listing(self) -> list[dict]:
        found = []
        for path in self.docs.iterdir():
            if DOC_ID.fullmatch(path.name) and (path / "meta.json").is_file():
                try:
                    found.append(json.loads((path / "meta.json").read_text(encoding="utf-8")))
                except (OSError, ValueError):
                    continue
        return sorted(found, key=lambda m: m.get("updated_at", ""), reverse=True)

    # ── create / delete ──
    def create(
        self,
        *,
        name: str,
        kind: str,
        main: str,
        encoding: str,
        bom: bool,
        text: str,
        original: bytes,
        files: dict[str, bytes] | None = None,
        bundle: Bundle | None = None,
        model: str = "",
    ) -> dict:
        doc_id = f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(3)}"
        path = self.docs / doc_id
        path.mkdir(parents=True)
        _write(path / "original.bin", original)
        for rel, data in (files or {}).items():
            _write(path / "files" / rel, data)
        for uuid, (_, data) in (bundle.parts if bundle else {}).items():
            _write(path / "parts" / uuid, data)
        _write(path / "versions" / "0.html", text.encode("utf-8"))
        (path / "events.jsonl").touch()
        meta = {
            "id": doc_id, "name": name, "kind": kind, "main": main, "encoding": encoding, "bom": bom,
            "size": len(original), "created_at": now(), "status": "idle", "model": model, "sdk_session": None,
            "turn": 0, "cost_usd": 0.0, "seq": 0, "head": 0, "events_n": 0, "told": 0, "check": None, "view": None,
            "hist": [{"n": 0, "by": "upload", "turn": 0, "at": now(), "what": "올린 원본"}],
        }  # fmt: skip
        if bundle:
            meta["bundle"] = bundle.meta()
        return self._save(meta)

    def delete(self, doc_id: str) -> None:
        meta = self.get(doc_id)
        if meta["status"] in ACTIVE:
            raise Busy("Claude 가 고치는 중입니다 — 멈춘 뒤에 지워 주세요.")
        path = self.dir(doc_id)
        _when_free(lambda: shutil.rmtree(path))

    # ── the document text ──
    def version_text(self, doc_id: str, n: int) -> str:
        return (self.dir(doc_id) / "versions" / f"{n}.html").read_bytes().decode("utf-8")

    def current(self, doc_id: str, meta: dict | None = None) -> str:
        meta = meta or self.get(doc_id)
        return self.version_text(doc_id, meta["hist"][meta["head"]]["n"])

    @staticmethod
    def version(meta: dict) -> int:
        """The number of the version the screen should show (changes whenever the head moves)."""
        return int(meta["hist"][meta["head"]]["n"])

    @staticmethod
    def has_version(meta: dict, n: int) -> bool:
        """Is n a version the document has now (undo and redo included)? Versions a new change dropped are not."""
        return any(h["n"] == n for h in meta["hist"])

    @staticmethod
    def can(meta: dict) -> dict[str, bool]:
        return {"undo": meta["head"] > 0, "redo": meta["head"] < len(meta["hist"]) - 1}

    def commit(
        self, doc_id: str, change: Callable[[str], tuple[str, list[str]]], by: str, turn: int = 0
    ) -> tuple[dict, list[str], bool]:
        """Apply change(text) -> (new text, what was done) to the current version under the lock, and write the
        result as the next version → (meta, what was done, changed?). An exception in change changes nothing.
        Versions after the head (what redo would bring back) are dropped by a new change."""
        with self.locked(doc_id):
            meta = self.get(doc_id)
            text = self.current(doc_id, meta)
            new, said = change(text)
            if new == text:
                return meta, said, False
            root = self.dir(doc_id)
            for gone in meta["hist"][meta["head"] + 1 :]:
                (root / "versions" / f"{gone['n']}.html").unlink(missing_ok=True)
            meta["seq"] += 1
            entry = {
                "n": meta["seq"],
                "by": by,
                "turn": turn if by == "ai" else 0,
                "at": now(),
                "what": " · ".join(said)[:WHAT_MAX],
            }
            meta["hist"] = meta["hist"][: meta["head"] + 1] + [entry]
            meta["head"] = len(meta["hist"]) - 1
            _write(root / "versions" / f"{entry['n']}.html", new.encode("utf-8"))
            return self._save(meta), said, True

    # ── the pages of a zip with several HTML files ──
    # One page is open at a time: the record's main, hist, head … are that page's. What they were for the others that
    # have been opened is kept in meta["pages"], so each page has its own undo.
    PAGE = ("main", "encoding", "bom", "bundle", "hist", "head", "check", "view")

    def others(self, doc_id: str, meta: dict) -> dict[str, tuple[dict, str]]:
        """The pages opened before and not open now: path → (their record, their current text)."""
        return {p: (m, self.current(doc_id, m)) for p, m in (meta.get("pages") or {}).items() if p != meta["main"]}

    def turn_page(self, doc_id: str, path: str, read: Callable[[bytes], tuple[str, dict, Bundle | None]]) -> dict:
        """Open another HTML file of the zip. read(its bytes) → (text, {"encoding", "bom"}, what was packed in it) is
        asked the first time."""
        with self.locked(doc_id):
            meta = self.get(doc_id)
            if meta["status"] in ACTIVE:
                raise Busy("Claude 가 고치는 중입니다 — 끝나거나 멈춘 뒤에 다른 파일을 여세요.")
            if path == meta["main"]:
                return meta
            root = self.dir(doc_id)
            pages = meta.get("pages") or {}
            pages[meta["main"]] = {key: meta.get(key) for key in self.PAGE}
            page = pages.pop(path, None)
            if page is None:
                file = root / "files" / path
                if not file.is_file():
                    raise NotFound("zip 안에 그 파일이 없습니다.")
                text, how, bundle = read(file.read_bytes())
                for uuid, (_, data) in (bundle.parts if bundle else {}).items():
                    _write(root / "parts" / uuid, data)
                meta["seq"] += 1
                _write(root / "versions" / f"{meta['seq']}.html", text.encode("utf-8"))
                first = {"n": meta["seq"], "by": "upload", "turn": 0, "at": now(), "what": "올린 원본"}
                page = {"main": path, "bundle": bundle.meta() if bundle else None, "hist": [first], "head": 0, **how}
            meta.update({key: page.get(key) for key in self.PAGE}, pages=pages)
            return self._save(meta)

    # ── undo / redo ──
    @staticmethod
    def _back(hist: list[dict], head: int) -> int:
        i = head
        if hist[i]["by"] == "ai":  # every version of that Claude turn, in a row, is one step
            while i - 1 >= 1 and hist[i - 1]["by"] == "ai" and hist[i - 1]["turn"] == hist[head]["turn"]:
                i -= 1
        return i - 1

    @staticmethod
    def _forward(hist: list[dict], head: int) -> int:
        i = head + 1
        if hist[i]["by"] == "ai":
            while (
                i + 1 < len(hist)
                and hist[i + 1]["by"] == "ai"
                and hist[i + 1]["turn"] == hist[head + 1]["turn"]
            ):
                i += 1
        return i

    def move(self, doc_id: str, kind: str, actor: str = "사람") -> dict:
        """Undo (kind 'undo') or redo one step. Refused while Claude is editing (the turn's steps are not finished)."""
        with self.locked(doc_id):
            meta = self.get(doc_id)
            if meta["status"] in ACTIVE:
                raise Busy(
                    "Claude 가 고치는 중에는 되돌리거나 다시 할 수 없습니다 — 끝나거나 멈춘 뒤에 해 주세요."
                )
            hist, head = meta["hist"], meta["head"]
            if kind == "undo":
                if head == 0:
                    raise StoreError("더 되돌릴 것이 없습니다.")
                to = self._back(hist, head)
                moved = hist[to + 1 : head + 1]
            else:
                if head >= len(hist) - 1:
                    raise StoreError("다시 할 것이 없습니다.")
                to = self._forward(hist, head)
                moved = hist[head + 1 : to + 1]
            meta["head"] = to
            meta = self._save(meta)
        whose = "Claude" if moved[0]["by"] == "ai" else "사람"
        self.append_event(
            doc_id,
            {"type": kind, "by": actor, "whose": whose, "what": " / ".join(e["what"] for e in moved)[:400]},
        )
        return meta

    # ── events ──
    def append_event(self, doc_id: str, event: dict) -> dict:
        with self.locked(doc_id):
            meta = self.get(doc_id)
            meta["events_n"] = int(meta.get("events_n") or 0) + 1
            event = {"n": meta["events_n"], "at": now(), **event}
            with open(self.dir(doc_id) / "events.jsonl", "a", encoding="utf-8") as out:
                out.write(json.dumps(event, ensure_ascii=False) + "\n")
            self._save(meta)
        return event

    def events(self, doc_id: str, after: int = 0) -> list[dict]:
        found = []
        with open(self.dir(doc_id) / "events.jsonl", encoding="utf-8") as lines:
            for line in lines:
                if line.strip():
                    event = json.loads(line)
                    if event["n"] > after:
                        found.append(event)
        return found

    # ── after a restart ──
    def recover(self) -> list[str]:
        """Turns that were running when the server stopped are over: mark them stopped (their edits stay as versions)."""
        fixed = []
        for meta in self.listing():
            if meta["status"] in ACTIVE:
                self.patch(meta["id"], status="stopped")
                self.append_event(
                    meta["id"],
                    {
                        "type": "stopped",
                        "text": "서버가 다시 시작되어 그 요청은 멈췄습니다. 그때까지 고친 것은 판으로 남아 있습니다.",
                    },
                )
                fixed.append(meta["id"])
        return fixed
