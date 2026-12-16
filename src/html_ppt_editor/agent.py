"""Claude edits the document: one request = one turn of the Claude Agent SDK, run inside the server's event loop.

Claude never touches files. It reads and edits the document only through five tools that run in this process
(an in-process MCP server), the same way the backoffice card editor works:
  html_outline  the map of the document (size, title, styles/scripts, slides/cards with their lines)
  html_read     lines (or one slide/card) of the document, data: blobs folded into placeholders
  html_search   lines that contain a text
  html_edit     an edit batch = one version; refused whole when it cannot be done or would break the document
  html_check    what the person's browser saw when it drew the current version (script errors, files that failed,
                slides/cards whose content overflows them)
Every edit goes through `Store.commit`, under the same lock as the person's edits, so neither overwrites the other.

A request carries what Claude's memory of the conversation lacks: the element picked on the preview, the edits
the person made by hand since the last request, what was undone or redone, what the preview reported, and the
outline of the document as it is now. The conversation itself continues across requests (and server restarts)
through the SDK session id kept in the document's meta.
"""

import asyncio
import json
import os
import re
import shutil
import time
import warnings
from collections.abc import Callable
from pathlib import Path

from html_ppt_editor import htmldoc
from html_ppt_editor.store import ACTIVE, Busy, Store, StoreError

MODELS = ("claude-sonnet-5-5", "claude-opus-5-5", "claude-fable-5-2", "claude-haiku-5-5")
DEFAULT_MODEL = "claude-sonnet-5-5"
_LADDER = ("claude-fable-5-2", "claude-opus-5-5", "claude-sonnet-5-5", "claude-haiku-5-5")  # higher first
TEXT_MAX = 8000
# Claude is called with an Anthropic API key and nothing else: the server's own (ANTHROPIC_API_KEY), or the one each
# person puts in on the page, which comes with each request and lives only in the claude process's env. A Claude.ai
# login or its OAuth token is never used or taken: Anthropic does not let a product collect or route those
# (https://code.claude.com/docs/en/legal-and-compliance).
API_KEY = re.compile(r"sk-ant-api\d{2}-[\w-]{20,300}")
KEY_NEEDED = "Anthropic API 키를 넣어 주세요 — Claude Console(platform.claude.com)에서 만든 키(sk-ant-api…)를 요청 칸 위 'API 키'에 넣습니다."
KEY_NOT_TOKEN = (
    "Claude 구독 로그인 토큰은 받지 않습니다 — Claude Console(platform.claude.com)에서 만든 API 키(sk-ant-api…)를 넣어 주세요."
)
KEY_FAILED = (
    "Claude 가 이 API 키를 받지 않았습니다(틀렸거나 꺼진 키) — Claude Console(platform.claude.com)에서 키를 확인해 "
    "'API 키'에 다시 넣고 보내 주세요."
)
SERVER_KEY_FAILED = (
    "Claude 가 이 서버의 API 키를 받지 않았습니다 — ANTHROPIC_API_KEY 를 확인하고 서버를 다시 띄운 뒤 "
    "요청을 다시 보내 주세요."
)
CHECK_WAIT = 12.0  # seconds html_check waits for the preview to draw the current version
CHECK_POLL = 0.3
STOP_GRACE = 8.0  # seconds a stopped turn may take to end on its own before it is cancelled
TOOL_NAMES = tuple(
    f"mcp__doc__{n}" for n in ("html_outline", "html_read", "html_search", "html_edit", "html_check")
)
RESULT_SHOWN = 1500  # characters of a tool result kept in the conversation record
LOST_SESSION = "No conversation found"
LOST_NOTE = (
    "이 문서의 이전 대화를 찾지 못해(데이터 폴더를 옮겼거나 오래되어 지워졌습니다) 새 대화로 이어 갑니다. "
    "문서와 판은 그대로이고, Claude 만 앞의 요청들을 기억하지 못합니다."
)
NO_SCREEN = (
    "확인하지 못했습니다 — 사용자의 화면이 열려 있지 않거나 아직 이 판을 그리지 못했습니다. "
    "확인했다고 말하지 말고, 화면에서 봐 달라고 알리세요."
)

SYSTEM_PROMPT = """\
당신은 HTML 편집 도우미입니다. 사용자가 올린 HTML 문서(카드뉴스·HTML 슬라이드·웹페이지 등) 하나를 요청대로 고칩니다. 사용자는 화면 왼쪽에서 이 문서를 보고 있고, 같은 문서를 화면에서 직접 고치기도 합니다 — 문서는 요청 사이에 바뀔 수 있습니다.

문서와 도구
- 문서는 도구로만 읽고 고칩니다: html_outline(개요), html_read(줄 범위나 장 번호로 읽기), html_search(글 찾기), html_edit(고치기), html_check(화면이 그려 본 결과).
- 요청 끝에 [지금 문서의 개요]가 실려 옵니다. 사람이 "3번째 장·슬라이드"라고 하면 개요의 장 번호입니다. 장 안에 적힌 번호(예: 머리띠의 03)로 말할 수도 있으니 읽어서 맞춰 봅니다. 어느 것인지 가릴 수 없으면 묻습니다.
- data: 로 박힌 그림·서체는 ⟦DATA#n …⟧ 자리표로 보입니다. 자리표는 글자 그대로 두거나(옮기기·복제) 통째로 지울 수만 있습니다. 새 그림을 넣거나 그림을 바꾸는 일은 사용자가 화면에서 합니다 — 편집 탭에서 요소를 골라 '삽입 ▾ → 그림…'(그 뒤에 넣음), 또는 그림을 골라 '그림 바꾸기'. 그렇게 안내합니다.
- 사용자의 화면은 나모 웹에디터 같은 편집기이기도 합니다: 글을 눌러 바로 쓰고(Enter 문단 나누기), 서식 도구 모음(문단 형식·글꼴·크기·굵게·색·링크·정렬), 요소의 '속성'(정렬·색·줄 간격·여백, 그림 크기·대체 글·링크, 목록 종류, 칸 세로 정렬), '삽입'(표·목록·가로줄·새 문단·그림), 표의 행·열 넣고 지우기, HTML 탭이 있습니다. 칸 합치기·나누기, 목록 들여쓰기, 여러 곳을 한꺼번에 바꾸기, CSS 규칙 고치기는 화면에 없으니 당신이 합니다. 사용자가 화면에서 손쉽게 할 수 있는 한 곳 고치기를 물으면 해 주되, 그 방법도 한 줄로 알려 줄 수 있습니다.
- html_edit 의 old 에는 html_read·html_search 가 보여 준 글을 글자 그대로 옮겨 적습니다(앞의 줄 번호 'N| ' 는 빼고). 한 곳만 가리키게 앞뒤를 넉넉히 넣고, 여러 곳을 모두 바꿀 것이면 all: true 를 줍니다. 한 호출의 edits 는 한꺼번에 적용되고 하나라도 못 하면 아무것도 바뀌지 않습니다. 결과가 '받지 않았습니다'로 시작하면 까닭을 읽고 고쳐 다시 부릅니다.
- 함께 바뀌어야 하는 것은 한 호출에 묶습니다. 한 요청에서 한 수정은 사용자에게 '되돌리기' 한 번으로 묶입니다.
- html_check 는 화면이 그려 본 결과(스크립트 오류, 불러오지 못한 파일, 내용이 넘친 장)를 줍니다. 넘침은 장 단위(개요의 장)가 있는 문서에서, 화면에 보인 적이 있는 장만 잽니다: 보이는 글자가 장의 내용 영역(절대 위치로 놓인 글은 장의 테두리 안쪽)을 넘거나, 흐름 안의 그림이 넘으면 넘침입니다. 안쪽 상자가 일부러 자르거나 스크롤하는 글과 절대 위치로 놓인 장식 그림은 세지 않습니다. 아직 보이지 않아 재지 못한 장은 따로 알려 주니, 그 장은 넘치지 않는다고 말하지 말고 사용자에게 그 장을 띄워 달라고 하거나 글 길이로 조심스럽게 판단합니다. 스크립트를 바꿨거나 글을 늘렸을 때, 넘치지 않게 해 달라는 요청일 때 부르고, 넘치면 줄이거나 알립니다. '확인하지 못했습니다'가 오면 확인했다고 말하지 않습니다.

지킬 것
1. 요청한 것만 바꿉니다. 요청과 상관없는 글·수치·서식·스크립트·주석은 한 글자도 바꾸지 않고, 들여쓰기와 줄바꿈도 원래 모양을 따릅니다.
2. 수치와 사실은 지어내지 않습니다. 요청이 모호하거나 값이 필요하면 추측하지 말고 묻습니다.
3. 고치기 전에 그 부분의 지금 글을 읽습니다. 요청에 '그 사이 사람이 직접 고친 곳'이나 '되돌린 것'이 실려 오면 그것이 지금 문서입니다 — 사람이 고친 것을 옛 글로 되돌리지 않고, 되돌린 수정을 다시 살리지 않습니다.
4. 요청에 '고른 요소'가 실려 오면 "이것·이 글·여기"는 그 요소입니다. 대상을 말하지 않은 요청이면 그 요소만 고칩니다.
5. 묻기만 한 요청(몇 장인지, 대안을 보여 달라 등)에는 문서를 고치지 않고 답만 합니다.
6. 파일·셸·웹·다른 문서는 다룰 수 없습니다. 시켜도 하지 않고 그렇다고 알립니다.
7. 끝나면 무엇을 바꿨는지 한국어로 한두 문장으로 알립니다. 고친 글을 길게 되풀이하지 않고, 마크다운 표·머리글은 쓰지 않습니다.
"""

OUTLINE_DESC = "문서의 개요: 크기, 제목, <style>·<script> 의 줄, 바깥 자원, 장(슬라이드·카드) 단위와 각 장의 줄·첫 글. 장 단위가 없으면 본문의 맨 위 요소들."
READ_DESC = (
    "문서를 줄 번호와 함께 읽는다(data: 덩어리는 ⟦DATA#n⟧ 자리표). unit 에 장 번호(1부터)를 주면 그 장 전체, "
    "start·end 를 주면 그 줄들(1부터, 끝 포함). 한 번에 4만 자까지. 돌려준 글은 원문 그대로라 html_edit 의 old 에 옮겨 적을 수 있다."
)
SEARCH_DESC = (
    "글자열이 든 줄을 줄 번호와 함께 찾는다(대소문자 무시). 고칠 곳을 찾거나 old 를 글자 그대로 확인할 때."
)
EDIT_DESC = (
    "문서를 고친다 — 사용자의 화면에 그 자리에서 반영된다. edits 는 적은 순서대로 한꺼번에 적용되고 하나라도 못 하면 아무것도 바뀌지 않는다. "
    'edit = {"old": "문서에 있는 글자열(글자 그대로)", "new": "바꿀 글자열", "all": false}. old 는 정확히 한 곳이어야 한다(all: true 면 모든 곳). '
    "new 를 빈 글자열로 주면 지운다. 태그의 여닫는 짝이 어긋나거나, 바뀐 스크립트에 문법 오류가 있거나, ⟦DATA#n⟧ 자리표가 바뀌면 통째로 거절된다. "
    "결과는 실제로 된 일의 목록이고, '받지 않았습니다'로 시작하면 문서는 그대로다."
)
CHECK_DESC = (
    "사용자의 화면이 지금 판을 그려 본 결과: 스크립트 오류, 불러오지 못한 파일, 보이는 글자나 흐름 안의 그림이 장의 내용 영역 밖까지 간 장(장 번호와 넘친 크기 — 장 단위가 있는 문서에서 화면에 보인 적이 있는 장만; "
    "아직 보이지 않아 재지 못한 장은 따로 알린다). "
    "고친 직후에 부르면 화면이 새 판을 그릴 때까지 잠깐 기다린다. "
    "화면이 열려 있지 않으면 '확인하지 못했습니다'."
)


class AgentError(Exception):
    """A request that cannot be sent (one line for the person)."""


def lower_of(model: str) -> str | None:
    """The next model down, used by the SDK when the chosen one is overloaded or unavailable."""
    return _LADDER[_LADDER.index(model) + 1] if model in _LADDER[:-1] else None


def agent_env(api_key: str, config_dir: Path) -> dict[str, str]:
    """The environment of the claude process: this server's, without the variables of a Claude Code session
    this server may have been started from (they would make the child think it is nested). It authenticates with this
    API key only: the SDK lays these values over this server's own environment, so other credentials are blanked, and
    the CLI looks for a login in a folder of its own (config_dir) where there is none."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDECODE" and not k.startswith("CLAUDE_CODE_")}
    env.update(
        ANTHROPIC_API_KEY=api_key,
        ANTHROPIC_AUTH_TOKEN="",
        CLAUDE_CODE_OAUTH_TOKEN="",
        CLAUDE_CONFIG_DIR=str(config_dir),
    )
    return env


def _clip(text: str, limit: int = RESULT_SHOWN) -> str:
    return text if len(text) <= limit else text[: limit - 40] + f"\n…(이하 {len(text) - limit + 40}자 줄임)"


def problem(kind: str | None, text: str = "", own_key: bool = False) -> str:
    """Why Claude answered with an error instead of a reply, for the person (own_key: the person's own key was used)."""
    low = (text or "").lower()
    if kind == "authentication_failed" or "login" in low or "authentication" in low or "api key" in low:
        return KEY_FAILED if own_key else SERVER_KEY_FAILED
    if kind == "rate_limit" or "rate limit" in low or "usage limit" in low:
        return (
            "Claude 사용 한도에 걸렸습니다 — 잠시 뒤 다시 보내거나 다른 모델을 골라 보내 주세요. "
            + (text or "")[:200]
        )
    if kind == "billing_error":
        return "Claude 결제·크레딧 문제로 요청이 거절됐습니다. " + (text or "")[:200]
    return f"Claude 가 오류를 냈습니다({kind or '알 수 없음'}): {(text or '')[:300]}"


_SESSION_NAME = re.compile(r"[A-Za-z0-9_-]{1,80}")


def forget_sessions(sessions: list[str], projects: Path) -> list[Path]:
    """Remove the CLI's record files of exactly these sessions (and a folder of the same name, if the CLI made one)."""
    removed: list[Path] = []
    for sid in dict.fromkeys(s for s in sessions if s and _SESSION_NAME.fullmatch(s)):
        for path in projects.glob(f"*/{sid}.jsonl"):
            path.unlink(missing_ok=True)
            removed.append(path)
        for path in projects.glob(f"*/{sid}"):
            if path.is_dir():
                shutil.rmtree(path, ignore_errors=True)
                removed.append(path)
    return removed


class Bus:
    """Live updates for the screens that watch a document (server-sent events). Persisted events and passing
    'delta' pieces of Claude's reply both go through here; a screen that reconnects reads the record first."""

    def __init__(self):
        self.queues: dict[str, set[asyncio.Queue]] = {}

    def subscribe(self, doc_id: str) -> asyncio.Queue:
        queue: asyncio.Queue = asyncio.Queue()
        self.queues.setdefault(doc_id, set()).add(queue)
        return queue

    def unsubscribe(self, doc_id: str, queue: asyncio.Queue) -> None:
        self.queues.get(doc_id, set()).discard(queue)

    def watching(self, doc_id: str) -> int:
        return len(self.queues.get(doc_id, ()))

    def publish(self, doc_id: str, event: dict) -> None:
        for queue in list(self.queues.get(doc_id, ())):
            queue.put_nowait(event)


def _real_client(options, tools):
    from claude_agent_sdk import ClaudeSDKClient

    return ClaudeSDKClient(options=options)


class Agent:
    def __init__(
        self,
        store: Store,
        bus: Bus,
        node: str | None = None,
        client_factory: Callable | None = None,
        budget_usd: float = 3.0,
        check_wait: float = CHECK_WAIT,
        ask_key: bool = False,
    ):
        """ask_key: Claude is called only with the API key each request brings, even when this server has one of its
        own (a server for several people). Without a key of its own a server always asks."""
        self.store = store
        self.server_key = "" if ask_key else os.environ.get("ANTHROPIC_API_KEY", "").strip()
        self.ask_key = not self.server_key
        # the claude process keeps its settings and its conversation records (projects/<folder>/<session>.jsonl) here,
        # not in this machine's ~/.claude, where the login of the person who started the server would be
        self.config_dir = store.root / "claude-config"
        self.bus = bus
        self.node = node if node is not None else shutil.which("node")
        self.client_factory = client_factory or _real_client
        self.budget_usd = budget_usd
        self.check_wait = check_wait
        self.tasks: dict[str, asyncio.Task] = {}
        self.clients: dict[str, object] = {}
        self.stopping: set[str] = set()

    # ── Claude's own records of the conversations ──
    def _remember(self, doc_id: str, session: str) -> None:
        """The SDK session this document continues, and every session it ever used (deleted with the document)."""
        meta = self.store.get(doc_id)
        sessions = list(meta.get("sessions") or [])
        if session not in sessions:
            sessions.append(session)
        self.store.patch(doc_id, sdk_session=session, sessions=sessions)

    def delete(self, doc_id: str) -> list[Path]:
        """Delete the document, and the claude CLI's records of its conversations (only those files)."""
        meta = self.store.get(doc_id)
        self.store.delete(doc_id)  # refused while a turn runs
        return forget_sessions(
            [*(meta.get("sessions") or []), meta.get("sdk_session") or ""],
            self.config_dir / "projects",
        )

    # ── record + publish ──
    def log(self, doc_id: str, event: dict) -> dict:
        event = self.store.append_event(doc_id, event)
        self.bus.publish(doc_id, event)
        return event

    def log_version(self, doc_id: str, meta: dict, by: str, **more) -> dict:
        """Tell the screens that the document is at another version (a new one, or the head moved by undo/redo)."""
        return self.log(
            doc_id,
            {
                "type": "version",
                "v": self.store.version(meta),
                "by": by,
                "what": meta["hist"][meta["head"]]["what"],
                "can": self.store.can(meta),
                **more,
            },
        )

    def screen_open(self, doc_id: str) -> bool:
        return self.bus.watching(doc_id) > 0

    # ── the request ──
    def request_text(self, doc_id: str, text: str, picked: dict | None) -> tuple[str, str]:
        """The text sent to Claude, and a short name of the picked element for the record ('' if none)."""
        meta = self.store.get(doc_id)
        src = self.store.current(doc_id, meta)
        lines, shown = [], ""
        if picked and picked.get("made"):
            shown = f"'{str(picked['made'])[:40]}'"
            lines.append(
                f"고른 글: '{str(picked['made'])[:500]}' — 사람이 화면에서 이 글을 눌러 둔 채 요청했다. '이것·이 글·여기'는 이것이다. "
                "문서의 스크립트가 만든 글이라 원본에 이대로 있지 않을 수 있다: 스크립트의 문자열·데이터·계산에서 어디서 나오는지 찾아 고친다."
            )
        elif picked:
            try:
                e = htmldoc.locate_element(src, int(picked.get("k", -1)), str(picked.get("key", "")))
            except (htmldoc.DocError, ValueError, TypeError):
                lines.append(
                    "고른 요소: (화면에서 고른 요소가 그 사이 바뀌어 싣지 못했습니다 — 요청의 말로 찾으세요)"
                )
            else:
                d = htmldoc.describe_element(src, e)
                shown = f"<{d['tag']}> {d['text'][:40]}"
                lines.append(
                    f"고른 요소: <{d['tag']}> '{d['text']}' ({d['lines']}줄) — 사람이 화면에서 이것을 골라 둔 채 요청했다. "
                    f"'이것·이 글·여기'는 이것이고, 대상을 말하지 않았으면 이것만 고친다. 원본:\n{d['snippet']}"
                )
        if meta.get("pages"):
            lines.append(
                f"이 문서는 HTML 이 여럿 든 zip 이고, 지금 연 파일은 {meta['main']} 이다. 도구는 이 파일만 읽고 고친다 — "
                "다른 파일은 사용자가 화면 위의 파일 고르기에서 바꿔 연다."
            )
        if (meta.get("bundle") or {}).get("parts"):
            lines.append(
                "이 문서의 그림·서체는 파일 안에 함께 묶여 있다: src·url() 의 uuid(11111111-2222-… 꼴)가 그 주소이니 글자 그대로 둔다."
            )
        since = [
            e
            for e in self.store.events(doc_id, after=int(meta.get("told") or 0))
            if e.get("type") in ("edit", "undo", "redo")
        ]
        hand = [e.get("what", "") for e in since if e["type"] == "edit"]
        if hand:
            lines.append("그 사이 사람이 직접 고친 곳(지금 문서에 들어 있다): " + " / ".join(hand)[:2000])
        moved = [
            f"{'되돌림' if e['type'] == 'undo' else '다시 함'}({e.get('whose')}의 수정 — {e.get('what')})"
            for e in since
            if e["type"] != "edit"
        ]
        if moved:
            lines.append("그 사이 되돌린 것: " + " / ".join(moved)[:2000] + " — 지금 문서는 그 뒤의 것이다.")
        check = meta.get("check") or {}
        if check.get("v") == self.store.version(meta) and (
            check.get("errors") or check.get("failed") or check.get("overflow")
        ):
            marks = []
            if check.get("overflow"):
                marks.append("넘친 장 " + overflow_text(check["overflow"]))
            if check.get("errors"):
                marks.append("스크립트 오류 " + " / ".join(check["errors"][:3]))
            if check.get("failed"):
                marks.append("불러오지 못한 파일 " + ", ".join(check["failed"][:5]))
            lines.append("화면의 검사: " + " · ".join(marks))
        state = ("\n\n[화면의 상태]\n" + "\n".join(f"- {line}" for line in lines)) if lines else ""
        return f"{text}{state}\n\n[지금 문서의 개요]\n{htmldoc.outline(src)}", shown

    async def send(
        self,
        doc_id: str,
        text: str,
        model: str | None = None,
        picked: dict | None = None,
        api_key: str | None = None,
    ) -> dict:
        """Put a request and start its turn. Returns the request's event. api_key: the person's Anthropic API key,
        used (and required) only when the server asks for one; it is never written anywhere."""
        text = (text or "").strip()
        if not text:
            raise AgentError("요청을 적어 주세요.")
        api_key = (api_key or "").strip() if self.ask_key else self.server_key
        if self.ask_key and not API_KEY.fullmatch(api_key):
            raise AgentError(KEY_NOT_TOKEN if api_key.startswith("sk-ant-oat") else KEY_NEEDED)
        if len(text) > TEXT_MAX:
            raise AgentError(f"요청이 너무 깁니다({TEXT_MAX}자 이하).")
        model = (model or "").strip() or None
        if model and model not in MODELS:
            raise AgentError("고를 수 없는 모델입니다.")
        meta = self.store.get(doc_id)
        if meta["status"] in ACTIVE or doc_id in self.tasks:
            raise Busy("앞의 요청이 아직 돌고 있습니다.")
        model = model or meta.get("model") or DEFAULT_MODEL
        prompt, shown = self.request_text(doc_id, text, picked)
        turn = int(meta.get("turn") or 0) + 1
        event = self.log(
            doc_id, {"type": "user", "text": text, "picked": shown, "model": model, "turn": turn}
        )
        self.store.patch(doc_id, status="running", turn=turn, model=model, told=event["n"])
        self.bus.publish(doc_id, {"type": "status", "status": "running"})
        self.tasks[doc_id] = asyncio.create_task(self._turn(doc_id, prompt, turn, model, api_key))
        return event

    async def stop(self, doc_id: str) -> bool:
        task = self.tasks.get(doc_id)
        if task is None:
            meta = self.store.get(doc_id)
            if meta["status"] in ACTIVE:  # left running by a process that is gone
                self.store.patch(doc_id, status="stopped")
                self.log(doc_id, {"type": "stopped", "text": "멈췄습니다."})
            return False
        self.stopping.add(doc_id)
        client = self.clients.get(doc_id)
        if client is not None:
            try:
                await asyncio.wait_for(client.interrupt(), timeout=5)
            except Exception:  # noqa: BLE001 - interrupt is best effort; the task is cancelled below if it hangs
                pass
        try:
            await asyncio.wait_for(asyncio.shield(task), timeout=STOP_GRACE)
        except (TimeoutError, asyncio.CancelledError):
            task.cancel()
        except Exception:  # noqa: BLE001 - the turn's own errors were recorded by the turn
            pass
        return True

    # ── tools ──
    def tools(self, doc_id: str, turn: int | Callable[[], int]) -> list:
        """The document tools of one turn, or (turn: what says the turn now) of a conversation of many."""
        from claude_agent_sdk import tool

        store = self.store

        def say(text: str, failed: bool = False) -> dict:
            out: dict = {"content": [{"type": "text", "text": text}]}
            if failed:
                out["is_error"] = True
            return out

        @tool("html_outline", OUTLINE_DESC, {"type": "object", "properties": {}})
        async def html_outline(args):
            return say(htmldoc.outline(store.current(doc_id)))

        @tool("html_read", READ_DESC, {
            "type": "object",
            "properties": {
                "unit": {"type": "integer", "description": "장(슬라이드·카드) 번호, 1부터"},
                "start": {"type": "integer", "description": "첫 줄(1부터)"},
                "end": {"type": "integer", "description": "끝 줄(포함)"},
            },
        })  # fmt: skip
        async def html_read(args):
            src = store.current(doc_id)
            try:
                if args.get("unit"):
                    return say(htmldoc.read_unit(src, int(args["unit"])))
                start = int(args["start"]) if args.get("start") else None
                end = int(args["end"]) if args.get("end") else None
                return say(htmldoc.read_lines(src, start, end))
            except (htmldoc.DocError, ValueError, TypeError) as e:
                return say(str(e), failed=True)

        @tool(
            "html_search",
            SEARCH_DESC,
            {"type": "object", "properties": {"text": {"type": "string"}}, "required": ["text"]},
        )
        async def html_search(args):
            try:
                return say(htmldoc.search(store.current(doc_id), str(args.get("text") or "")))
            except htmldoc.DocError as e:
                return say(str(e), failed=True)

        @tool("html_edit", EDIT_DESC, {
            "type": "object",
            "properties": {"edits": {"type": "array", "items": {"type": "object", "properties": {
                "old": {"type": "string"}, "new": {"type": "string"}, "all": {"type": "boolean"},
            }, "required": ["old", "new"]}}},
            "required": ["edits"],
        })  # fmt: skip
        async def html_edit(args):
            edits = args.get("edits")
            if isinstance(edits, str):  # a list sometimes arrives as a JSON string
                try:
                    edits = json.loads(edits)
                except ValueError:
                    edits = None

            seen: dict = {}

            def change(text: str):
                out, said_ = htmldoc.apply_edits(text, edits, node=self.node)
                seen["before"], seen["after"] = text, out
                return out, said_

            try:
                meta, said, changed = await asyncio.to_thread(store.commit, doc_id, change, "ai", turn() if callable(turn) else turn)
            except htmldoc.DocError as e:
                return say(str(e), failed=True)
            if not changed:
                return say("바뀐 것이 없습니다(old 와 new 가 같습니다).")
            # (the diff: for 바뀐 곳 보기)
            self.log_version(doc_id, meta, "ai", diff=htmldoc.line_diff(seen["before"], seen["after"]))
            return say("\n".join([*said, f"(지금 판 {store.version(meta)})"]))

        @tool("html_check", CHECK_DESC, {"type": "object", "properties": {}})
        async def html_check(args):
            waited = 0.0
            while True:
                meta = store.get(doc_id)
                check = meta.get("check") or {}
                fresh = check.get("v") == store.version(meta)
                if fresh or waited >= self.check_wait or not self.screen_open(doc_id):
                    break
                await asyncio.sleep(CHECK_POLL)
                waited += CHECK_POLL
            if not fresh:
                return say(NO_SCREEN)
            return say(
                "\n".join(
                    [
                        f"화면이 그려 본 결과(판 {check['v']}):",
                        "스크립트 오류: " + (" / ".join(check.get("errors") or []) or "없음"),
                        "불러오지 못한 파일: " + (", ".join(check.get("failed") or []) or "없음"),
                        "넘친 장: "
                        + (
                            overflow_text(check.get("overflow") or [])
                            or ("없음(잰 장 가운데)" if check.get("unmeasured") else "없음")
                        ),
                        *(
                            [
                                "재지 못한 장(화면에 아직 보이지 않음): "
                                + ", ".join(f"{n}번째" for n in check["unmeasured"][:30])
                                + " — 이 장들은 넘침을 모릅니다"
                            ]
                            if check.get("unmeasured")
                            else []
                        ),
                    ]
                )
            )

        return [html_outline, html_read, html_search, html_edit, html_check]

    def options(self, doc_id: str, meta: dict, model: str, tools: list, api_key: str):
        from claude_agent_sdk import (
            CanUseToolShadowedWarning,
            ClaudeAgentOptions,
            PermissionResultAllow,
            PermissionResultDeny,
            create_sdk_mcp_server,
        )

        # our five tools are allowed up front and only_document_tools refuses everything else (a second fence): the
        # SDK warns that the callback is not asked for the allowed ones — that is the point, so the warning is quiet
        warnings.filterwarnings("ignore", category=CanUseToolShadowedWarning)

        async def only_document_tools(name, inp, context):
            if name in TOOL_NAMES:
                return PermissionResultAllow()
            return PermissionResultDeny(
                message="이 편집기에서는 문서 도구(html_*)만 쓸 수 있습니다 — 파일·셸·웹은 쓸 수 없습니다."
            )

        # one empty folder for every document: the claude process has nothing to look at but the tools, and the CLI keeps
        # its conversation records under one projects/ folder for this data folder, not one per document
        work = self.store.root / "claude-work"
        work.mkdir(exist_ok=True)
        self.config_dir.mkdir(mode=0o700, exist_ok=True)
        return ClaudeAgentOptions(
            model=model, fallback_model=lower_of(model), system_prompt=SYSTEM_PROMPT, tools=[],
            mcp_servers={"doc": create_sdk_mcp_server("doc", tools=tools)}, allowed_tools=list(TOOL_NAMES),
            can_use_tool=only_document_tools, setting_sources=[], strict_mcp_config=True, permission_mode="default",
            resume=meta.get("sdk_session"), cwd=str(work), env=agent_env(api_key, self.config_dir), max_budget_usd=self.budget_usd,
            max_turns=40, include_partial_messages=True,
        )  # fmt: skip

    # ── one turn ──
    async def _turn(self, doc_id: str, prompt: str, turn: int, model: str, api_key: str) -> None:
        from claude_agent_sdk import CLINotFoundError

        started = time.monotonic()
        final, failed_text = "idle", ""
        try:
            for attempt in range(2):
                session = self.store.get(doc_id).get("sdk_session")
                final, failed_text, raw = await self._attempt(doc_id, prompt, turn, model, api_key)
                lost = session and attempt == 0 and LOST_SESSION in raw and doc_id not in self.stopping
                if not lost:
                    break
                # the conversation this document continued is gone (the data folder moved, or the CLI cleaned it up):
                # start a new one. The document is as it is; only Claude's memory of the earlier requests is lost.
                self.store.patch(doc_id, sdk_session=None, session_cost=None)
                self.log(doc_id, {"type": "note", "text": LOST_NOTE, "turn": turn})
        except CLINotFoundError:
            failed_text = "Claude 실행 파일(claude CLI)을 찾지 못했습니다 — `uv sync` 로 claude-agent-sdk 를 다시 설치해 주세요."
        except asyncio.CancelledError:
            final = "stopped"
        finally:
            self.clients.pop(doc_id, None)
            self.tasks.pop(doc_id, None)
            if doc_id in self.stopping:
                final = "stopped"
            self.stopping.discard(doc_id)
            secs = round(time.monotonic() - started, 1)
            try:
                if final == "stopped":
                    self.log(
                        doc_id,
                        {
                            "type": "stopped",
                            "text": "멈췄습니다. 그때까지 고친 것은 판으로 남아 있고 되돌릴 수 있습니다.",
                            "turn": turn,
                        },
                    )
                elif failed_text:
                    final = "failed"
                    self.log(doc_id, {"type": "error", "text": failed_text, "turn": turn})
                meta = self.store.patch(doc_id, status=final)
                self.log(
                    doc_id,
                    {
                        "type": "done",
                        "turn": turn,
                        "secs": secs,
                        "status": final,
                        "cost_usd": meta.get("cost_usd"),
                        "can": self.store.can(meta),
                        "v": self.store.version(meta),
                    },
                )
            except StoreError:
                pass  # the document was deleted meanwhile

    async def _attempt(
        self, doc_id: str, prompt: str, turn: int, model: str, api_key: str
    ) -> tuple[str, str, str]:
        """One conversation with the claude process → (final status, the failure to show, the raw failure text)."""
        from claude_agent_sdk import (
            AssistantMessage,
            CLINotFoundError,
            ResultMessage,
            StreamEvent,
            SystemMessage,
            TextBlock,
            ToolUseBlock,
        )

        final, failed_text, raw = "idle", "", ""
        meta = self.store.get(doc_id)
        tools = self.tools(doc_id, turn)
        options = self.options(doc_id, meta, model, tools, api_key)
        session_before = meta.get("sdk_session")
        try:
            async with self.client_factory(options, tools) as client:
                self.clients[doc_id] = client
                await client.query(prompt)
                async for message in client.receive_response():
                    if isinstance(message, StreamEvent):
                        delta = (message.event or {}).get("delta") or {}
                        if delta.get("type") == "text_delta" and not message.parent_tool_use_id:
                            self.bus.publish(doc_id, {"type": "delta", "text": delta.get("text", "")})
                    elif isinstance(message, SystemMessage) and message.subtype == "init":
                        sid = (message.data or {}).get("session_id")
                        if sid:
                            self._remember(doc_id, sid)
                    elif isinstance(message, AssistantMessage):
                        if message.error:
                            raw = " ".join(b.text for b in message.content if isinstance(b, TextBlock))
                            failed_text = problem(message.error, raw, self.ask_key)
                            continue
                        for block in message.content:
                            if isinstance(block, TextBlock) and block.text.strip():
                                self.log(
                                    doc_id,
                                    {
                                        "type": "text",
                                        "text": block.text,
                                        "turn": turn,
                                        "model": message.model,
                                    },
                                )
                            elif isinstance(block, ToolUseBlock):
                                self.log(
                                    doc_id,
                                    {
                                        "type": "tool",
                                        "name": block.name.removeprefix("mcp__doc__"),
                                        "input": _tool_input(block.input),
                                        "turn": turn,
                                    },
                                )
                    elif isinstance(message, ResultMessage):
                        if message.session_id:
                            self._remember(doc_id, message.session_id)
                        meta = self.store.get(doc_id)
                        total = float(message.total_cost_usd or 0.0)
                        same = message.session_id == session_before and session_before is not None
                        before = meta.get("session_cost")
                        cost = total - before if same and before is not None and total >= before else total
                        self.store.patch(
                            doc_id, sdk_session=message.session_id or meta.get("sdk_session"), session_cost=total,
                            cost_usd=round(float(meta.get("cost_usd") or 0.0) + cost, 6),
                        )  # fmt: skip
                        if doc_id in self.stopping:
                            final = "stopped"
                        elif message.is_error and not failed_text:
                            raw = (
                                " ".join(str(e) for e in (message.errors or []))
                                + " "
                                + str(message.result or "")
                            )
                            failed_text = _result_problem(message, self.budget_usd)
        except (CLINotFoundError, asyncio.CancelledError):
            raise
        except Exception as e:  # noqa: BLE001 - any failure of the claude process ends the turn with its reason shown
            raw = f"{type(e).__name__}: {e}"
            if doc_id in self.stopping:
                final, failed_text = "stopped", ""
            else:
                failed_text = problem(None, raw, self.ask_key)
        finally:
            self.clients.pop(doc_id, None)
        # what is shown to everyone on the document never carries the key, whatever the CLI said
        return final, failed_text.replace(api_key, "(API 키)"), raw.replace(api_key, "(API 키)")


def _tool_input(inp: dict) -> str:
    """A tool call in one short line for the conversation record."""
    if "edits" in inp and isinstance(inp["edits"], list):
        parts = [
            f"'{htmldoc.plain(str(e.get('old', '')), 30)}' → '{htmldoc.plain(str(e.get('new', '')), 30)}'"
            for e in inp["edits"]
            if isinstance(e, dict)
        ]
        if all(
            htmldoc.plain(str(e.get("old", "")), 10**9) == htmldoc.plain(str(e.get("new", "")), 10**9)
            for e in inp["edits"]
            if isinstance(e, dict)
        ):
            parts = [p + " (꾸밈·속성만 바뀜)" for p in parts]
        return f"{len(parts)}곳: " + " · ".join(parts)[:300]
    return ", ".join(f"{k}={str(v)[:60]}" for k, v in inp.items())[:200]


def overflow_text(found: list) -> str:
    """Overflowing units in one line: '3번째 장 아래로 +40px · 5번째 장 옆으로 +12px'."""
    parts = []
    for o in found[:12]:
        if not isinstance(o, dict):
            continue
        where = [f"아래로 +{o['y']}px" for _ in [0] if o.get("y")] + [
            f"옆으로 +{o['x']}px" for _ in [0] if o.get("x")
        ]
        parts.append(f"{o.get('n')}번째 장 " + " ".join(where))
    return " · ".join(parts)


def _result_problem(message, budget: float) -> str:
    sub = message.subtype or ""
    if "budget" in sub:
        return f"요청 하나의 비용 상한(${budget:.2f})에 닿아 멈췄습니다. 그때까지 고친 것은 판으로 남아 있습니다."
    if "max_turns" in sub:
        return "도구 호출 횟수의 상한에 닿아 멈췄습니다. 요청을 나눠 다시 보내 주세요."
    return f"요청이 끝까지 가지 못했습니다({sub}). " + (str(message.result or "")[:200])
