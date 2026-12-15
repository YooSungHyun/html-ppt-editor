"""The turn runner with a stand-in for the Claude SDK client (the external service). The stand-in plays a script:
it calls the real document tools the way Claude would, and yields the SDK's own message types."""

import asyncio
import re
from pathlib import Path

import pytest
from claude_agent_sdk import (
    AssistantMessage,
    CLINotFoundError,
    ResultMessage,
    StreamEvent,
    SystemMessage,
    TextBlock,
    ToolUseBlock,
)

from html_ppt_editor import htmldoc
from html_ppt_editor.agent import NO_SCREEN, TOOL_NAMES, Agent, AgentError, Bus
from html_ppt_editor.store import Busy, Store

FIX = Path(__file__).parent / "fixtures"
CARD = (FIX / "cardnews.html").read_text(encoding="utf-8")
BASE64_RUN = re.compile(r"[A-Za-z0-9+/=]{200,}")


class FakeClient:
    def __init__(self, script, tools, options, log):
        self.script, self.options, self.log = script, options, log
        self.handlers = {t.name: t.handler for t in tools}
        self.interrupted = asyncio.Event()
        log["options"] = options
        log.setdefault("results", [])
        log.setdefault("prompts", [])

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False

    async def query(self, prompt):
        self.log["prompts"].append(prompt)

    async def interrupt(self):
        self.interrupted.set()

    async def receive_response(self):
        for step in self.script:
            kind = step[0]
            if kind == "init":
                yield SystemMessage("init", {"session_id": step[1]})
            elif kind == "delta":
                yield StreamEvent(
                    "u",
                    "s",
                    {"type": "content_block_delta", "delta": {"type": "text_delta", "text": step[1]}},
                )
            elif kind == "tool":
                yield AssistantMessage(
                    [ToolUseBlock("t1", "mcp__doc__" + step[1], step[2])], "claude-sonnet-5-5"
                )
                self.log["results"].append(await self.handlers[step[1]](step[2]))
            elif kind == "text":
                yield AssistantMessage([TextBlock(step[1])], "claude-sonnet-5-5")
            elif kind == "error":
                yield AssistantMessage([TextBlock(step[2])], "claude-sonnet-5-5", error=step[1])
            elif kind == "wait":
                await self.interrupted.wait()
                yield ResultMessage("error_during_execution", 1, 1, True, 1, "sess-1", total_cost_usd=0.01)
                return
            elif kind == "end":  # a turn that ends with an error result of this subtype
                yield ResultMessage(step[1], 1, 1, True, 1, "sess-1", total_cost_usd=0.02)
                return
            elif kind == "result":
                cost, sid = step[1], step[2] if len(step) > 2 else "sess-1"
                yield ResultMessage("success", 10, 10, False, 2, sid, total_cost_usd=cost)
            elif kind == "raise":
                raise step[1]


def _setup(tmp_path, text=CARD, **kw):
    store = Store(tmp_path)
    doc = store.create(
        name="c.html",
        kind="html",
        main="c.html",
        encoding="utf-8",
        bom=False,
        text=text,
        original=text.encode(),
    )["id"]
    log: dict = {}
    scripts: list = []

    def factory(options, tools):
        return FakeClient(scripts.pop(0), tools, options, log)

    agent = Agent(store, Bus(), client_factory=factory, **kw)
    return store, doc, agent, scripts, log


def _run_turn(agent, doc, text, **kw):
    async def go():
        await agent.send(doc, text, **kw)
        await agent.tasks[doc]

    asyncio.run(go())


def test_a_turn_edits_the_document_records_everything_and_keeps_the_session(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    scripts.append(
        [
            ("init", "sess-1"),
            ("tool", "html_read", {"unit": 3}),
            (
                "tool",
                "html_edit",
                {"edits": [{"old": "석 달 연속<br>늘었습니다", "new": "석 달 연속<br>올랐습니다"}]},
            ),
            ("delta", "3번째 장 제목을 "),
            ("text", "3번째 장 제목을 바꿨습니다."),
            ("result", 0.02),
        ]
    )
    _run_turn(agent, doc, "3번째 장 제목의 '늘었습니다'를 '올랐습니다'로")
    assert store.current(doc) == CARD.replace("석 달 연속<br>늘었습니다", "석 달 연속<br>올랐습니다")
    meta = store.get(doc)
    assert meta["status"] == "idle" and meta["turn"] == 1 and meta["sdk_session"] == "sess-1"
    assert meta["cost_usd"] == pytest.approx(0.02) and store.version(meta) == 1
    assert meta["hist"][1]["by"] == "ai" and meta["hist"][1]["turn"] == 1
    kinds = [e["type"] for e in store.events(doc)]
    assert kinds == ["user", "tool", "tool", "version", "text", "done"]
    assert "(지금 판 1)" in log["results"][1]["content"][0]["text"]
    options = log["options"]
    assert options.tools == [] and options.allowed_tools == list(TOOL_NAMES) and options.setting_sources == []
    assert (
        options.resume is None
        and options.model == "claude-sonnet-5-5"
        and options.fallback_model == "claude-haiku-5-5"
    )
    # the next turn continues the same SDK conversation
    scripts.append([("init", "sess-1"), ("text", "네."), ("result", 0.05)])
    _run_turn(agent, doc, "고마워")
    assert log["options"].resume == "sess-1"
    assert store.get(doc)["cost_usd"] == pytest.approx(0.05)  # 0.02 + (0.05 cumulative - 0.02)


def test_question_only_turn_makes_no_version(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append([("tool", "html_outline", {}), ("text", "카드는 5장입니다."), ("result", 0.01)])
    _run_turn(agent, doc, "몇 장이야?")
    meta = store.get(doc)
    assert store.version(meta) == 0 and store.current(doc) == CARD and meta["status"] == "idle"


def test_a_refused_edit_changes_nothing_and_a_retry_succeeds(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    scripts.append(
        [
            ("tool", "html_edit", {"edits": [{"old": "<li>", "new": "<li class='x'>"}]}),  # several places
            (
                "tool",
                "html_edit",
                {"edits": [{"old": "다음 호는 11월 1일에", "new": "다음 호는 11월 2일에"}]},
            ),
            ("result", 0.01),
        ]
    )
    _run_turn(agent, doc, "다음 호 날짜를 11월 2일로")
    assert log["results"][0].get("is_error") and "곳에 있습니다" in log["results"][0]["content"][0]["text"]
    assert store.current(doc) == CARD.replace("다음 호는 11월 1일에", "다음 호는 11월 2일에")
    assert store.version(store.get(doc)) == 1


def test_the_request_carries_pick_hand_edits_undos_checks_and_outline_and_never_base64(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    # a hand edit and an undo/redo before the request, and a preview report for the current version
    frags = htmldoc.fragments(CARD)
    n = next(
        i for i, f in enumerate(frags) if CARD[f.inner : f.inner_end] == "다음 호는 11월 1일에 나옵니다."
    )

    def hand(text):
        return htmldoc.patch_fragment(text, n, "다음 호는 11월 1일에 나옵니다.", "다음 호는 곧 나옵니다."), [
            "<p> '다음 호는 11월 1일에…' → '다음 호는 곧 나옵니다.'"
        ]

    meta, said, _ = store.commit(doc, hand, "user")
    store.append_event(doc, {"type": "edit", "by": "사람", "what": said[0]})
    store.move(doc, "undo")
    store.move(doc, "redo")
    store.patch(doc, check={"v": 1, "errors": ["TypeError: x is undefined"], "failed": ["img/night.jpg"]})
    k = next(
        i
        for i, e in enumerate(htmldoc.elements(store.current(doc)))
        if e.tag == "img" and "logo" in store.current(doc)[e.start : e.end]
    )
    key = htmldoc.elements(store.current(doc))[k].key
    scripts.append(
        [
            ("tool", "html_outline", {}),
            ("tool", "html_read", {"start": 1, "end": 80}),
            ("tool", "html_read", {"unit": 1}),
            ("tool", "html_search", {"text": "font"}),
            ("result", 0.01),
        ]
    )
    _run_turn(agent, doc, "이 그림 지워줘", picked={"k": k, "key": key})
    prompt = log["prompts"][0]
    assert prompt.startswith("이 그림 지워줘\n\n[화면의 상태]")
    assert "고른 요소: <img> '[그림]'" in prompt and 'class="logo"' in prompt
    assert "그 사이 사람이 직접 고친 곳" in prompt and "다음 호는 곧 나옵니다." in prompt
    assert "그 사이 되돌린 것: 되돌림(사람의 수정" in prompt and "다시 함(사람의 수정" in prompt
    assert "스크립트 오류 TypeError" in prompt and "img/night.jpg" in prompt
    assert "[지금 문서의 개요]" in prompt and "장 단위: <section class=card> 5개" in prompt
    for text in [prompt] + [r["content"][0]["text"] for r in log["results"]]:
        assert not BASE64_RUN.search(text), "a long base64 run reached Claude"
    assert store.events(doc)[-1]["type"] == "done"
    # the next request carries only what happened after this one
    scripts.append([("result", 0.01)])
    _run_turn(agent, doc, "다음 요청")
    assert "그 사이 사람이 직접 고친 곳" not in log["prompts"][1] and "되돌린 것" not in log["prompts"][1]


def test_a_stale_pick_is_said_not_sent(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    scripts.append([("result", 0.01)])
    _run_turn(agent, doc, "이거 고쳐줘", picked={"k": 3, "key": "0" * 12})
    assert "그 사이 바뀌어 싣지 못했습니다" in log["prompts"][0]


def test_a_refused_server_key_is_shown_and_the_turn_fails(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append([("error", "authentication_failed", "Invalid API key"), ("result", 0.0)])
    _run_turn(agent, doc, "제목 바꿔줘")
    meta = store.get(doc)
    errors = [e for e in store.events(doc) if e["type"] == "error"]
    assert meta["status"] == "failed" and "ANTHROPIC_API_KEY 를 확인" in errors[0]["text"]
    assert store.current(doc) == CARD
    scripts.append([("result", 0.01)])
    _run_turn(agent, doc, "다시")  # a failed document can be sent to again
    assert store.get(doc)["status"] == "idle"


def test_a_usage_limit_is_explained_and_the_document_can_be_sent_again(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append([("error", "rate_limit", "You've hit your usage limit"), ("result", 0.0)])
    _run_turn(agent, doc, "제목 바꿔줘")
    errors = [e for e in store.events(doc) if e["type"] == "error"]
    assert store.get(doc)["status"] == "failed" and "사용 한도에 걸렸습니다" in errors[0]["text"]
    assert store.current(doc) == CARD
    scripts.append([("result", 0.01)])
    _run_turn(agent, doc, "다시")
    assert store.get(doc)["status"] == "idle"


def test_a_turn_stopped_by_the_budget_says_so_and_keeps_its_edits(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append(
        [
            ("tool", "html_edit", {"edits": [{"old": "고맙습니다", "new": "감사합니다"}]}),
            ("end", "error_max_budget_usd"),
        ]
    )
    _run_turn(agent, doc, "마지막 장 고쳐줘")
    errors = [e for e in store.events(doc) if e["type"] == "error"]
    assert "비용 상한" in errors[0]["text"]
    assert "감사합니다" in store.current(doc) and store.version(store.get(doc)) == 1


def test_missing_claude_cli_is_explained(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append([("raise", CLINotFoundError("no claude"))])
    _run_turn(agent, doc, "제목 바꿔줘")
    assert "claude CLI" in [e for e in store.events(doc) if e["type"] == "error"][0]["text"]


def test_stop_ends_the_turn_and_keeps_the_edits_made_so_far(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append(
        [("tool", "html_edit", {"edits": [{"old": "고맙습니다", "new": "감사합니다"}]}), ("wait",)]
    )

    async def go():
        await agent.send(doc, "마지막 장 고쳐줘")
        task = agent.tasks[doc]
        for _ in range(100):
            if store.version(store.get(doc)) == 1:
                break
            await asyncio.sleep(0.01)
        with pytest.raises(Busy):
            await agent.send(doc, "또")
        with pytest.raises(Busy):
            store.move(doc, "undo")  # no undo while the turn runs
        assert await agent.stop(doc)
        await asyncio.gather(task, return_exceptions=True)

    asyncio.run(go())
    meta = store.get(doc)
    assert meta["status"] == "stopped" and "감사합니다" in store.current(doc)
    assert [e["type"] for e in store.events(doc)][-2:] == ["stopped", "done"]
    store.move(doc, "undo")  # after the stop the turn's edit can be undone
    assert store.current(doc) == CARD


def test_send_refuses_empty_too_long_and_unknown_model(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)

    async def go():
        for text, model in (("", None), ("x" * 9000, None), ("hi", "gpt-4")):
            with pytest.raises(AgentError):
                await agent.send(doc, text, model=model)

    asyncio.run(go())
    assert store.events(doc) == []


def test_a_chosen_model_is_used_and_remembered(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    scripts.append([("result", 0.01)])
    _run_turn(agent, doc, "hi", model="claude-opus-5-5")
    assert log["options"].model == "claude-opus-5-5" and store.get(doc)["model"] == "claude-opus-5-5"
    assert store.events(doc)[0]["model"] == "claude-opus-5-5"


def test_html_check_reports_the_preview_or_says_it_could_not(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path, check_wait=0.5)
    scripts.append([("tool", "html_check", {}), ("result", 0.0)])
    _run_turn(agent, doc, "확인해줘")  # no screen open
    assert log["results"][0]["content"][0]["text"] == NO_SCREEN

    async def with_screen(report):
        queue = agent.bus.subscribe(doc)  # a screen watches the document
        if report:
            store.patch(doc, check={"v": 0, "errors": ["ReferenceError: chart is not defined"], "failed": []})
        await agent.send(doc, "확인해줘")
        await agent.tasks[doc]
        agent.bus.unsubscribe(doc, queue)

    scripts.append([("tool", "html_check", {}), ("result", 0.0)])
    asyncio.run(with_screen(report=True))
    assert "ReferenceError: chart is not defined" in log["results"][1]["content"][0]["text"]
    store.patch(doc, check={"v": 99})  # a report for another version does not count
    scripts.append([("tool", "html_check", {}), ("result", 0.0)])
    asyncio.run(with_screen(report=False))  # waits, then gives up
    assert log["results"][2]["content"][0]["text"] == NO_SCREEN


def test_deltas_are_published_live_but_not_recorded(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    scripts.append([("delta", "안"), ("delta", "녕"), ("text", "안녕"), ("result", 0.0)])
    seen = []

    async def go():
        queue = agent.bus.subscribe(doc)
        await agent.send(doc, "인사")
        await agent.tasks[doc]
        while not queue.empty():
            seen.append(queue.get_nowait())

    asyncio.run(go())
    assert [e["text"] for e in seen if e["type"] == "delta"] == ["안", "녕"]
    assert "delta" not in [e["type"] for e in store.events(doc)]


def test_a_lost_conversation_is_started_again_once_and_said(tmp_path):
    from claude_agent_sdk import ResultError  # noqa: F401 - the SDK's own error type for an error result

    store, doc, agent, scripts, log = _setup(tmp_path)
    store.patch(doc, sdk_session="gone-1234")
    scripts.append(
        [
            (
                "raise",
                RuntimeError(
                    "Claude Code returned an error result: No conversation found with session ID: gone-1234"
                ),
            )
        ]
    )
    scripts.append([("init", "fresh-1"), ("text", "카드는 5장입니다."), ("result", 0.01, "fresh-1")])
    _run_turn(agent, doc, "몇 장이야?")
    meta = store.get(doc)
    kinds = [e["type"] for e in store.events(doc)]
    assert meta["status"] == "idle" and meta["sdk_session"] == "fresh-1"
    assert (
        kinds == ["user", "note", "text", "done"] and "이전 대화를 찾지 못해" in store.events(doc)[1]["text"]
    )
    assert log["options"].resume is None  # the second attempt starts a new conversation


def test_other_failures_are_not_retried(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path)
    store.patch(doc, sdk_session="s-1")
    scripts.append([("raise", RuntimeError("Connection reset"))])
    scripts.append([("result", 0.0)])  # must not be used
    _run_turn(agent, doc, "hi")
    assert store.get(doc)["status"] == "failed" and len(scripts) == 1


def test_every_document_shares_one_working_folder(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    scripts.append([("result", 0.0)])
    _run_turn(agent, doc, "hi")
    assert log["options"].cwd == str(tmp_path / "claude-work")


def test_deleting_a_document_removes_only_its_claude_records(tmp_path):
    projects = tmp_path / "data" / "claude-config" / "projects" / "-data-claude-work"
    projects.mkdir(parents=True)
    store, doc, agent, scripts, _ = _setup(tmp_path / "data")
    scripts.append([("init", "sess-a"), ("result", 0.0, "sess-a")])
    _run_turn(agent, doc, "hi")
    store.patch(doc, sdk_session="sess-b")  # a later conversation (as after a lost session)
    scripts.append([("init", "sess-b"), ("result", 0.0, "sess-b")])
    _run_turn(agent, doc, "hi again")
    assert store.get(doc)["sessions"] == ["sess-a", "sess-b"]
    for name in ("sess-a.jsonl", "sess-b.jsonl", "someone-else.jsonl"):
        (projects / name).write_text("{}")
    (projects / "sess-a").mkdir()
    removed = agent.delete(doc)
    assert sorted(p.name for p in removed) == ["sess-a", "sess-a.jsonl", "sess-b.jsonl"]
    assert [p.name for p in projects.iterdir()] == ["someone-else.jsonl"]


def test_session_names_that_could_reach_other_files_are_ignored(tmp_path):
    from html_ppt_editor.agent import forget_sessions

    (tmp_path / "p" / "x").mkdir(parents=True)
    (tmp_path / "p" / "x" / "keep.jsonl").write_text("{}")
    assert forget_sessions(["../x/keep", "*", "x/keep", ""], projects=tmp_path / "p") == []
    assert (tmp_path / "p" / "x" / "keep.jsonl").exists()


def test_overflow_reaches_claude_through_html_check_and_the_request(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path, check_wait=0.3)

    async def go():
        queue = agent.bus.subscribe(doc)
        store.patch(doc, check={"v": 0, "errors": [], "failed": [], "overflow": [{"n": 3, "y": 42, "x": 0}]})
        await agent.send(doc, "넘치지 않게 해줘")
        await agent.tasks[doc]
        agent.bus.unsubscribe(doc, queue)

    scripts.append([("tool", "html_check", {}), ("result", 0.0)])
    asyncio.run(go())
    assert "화면의 검사: 넘친 장 3번째 장 아래로 +42px" in log["prompts"][0]
    assert "넘친 장: 3번째 장 아래로 +42px" in log["results"][0]["content"][0]["text"]


def test_html_check_says_none_when_nothing_overflows(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path, check_wait=0.3)

    async def go():
        queue = agent.bus.subscribe(doc)
        store.patch(doc, check={"v": 0, "errors": [], "failed": [], "overflow": []})
        await agent.send(doc, "확인")
        await agent.tasks[doc]
        agent.bus.unsubscribe(doc, queue)

    scripts.append([("tool", "html_check", {}), ("result", 0.0)])
    asyncio.run(go())
    assert "넘친 장: 없음" in log["results"][0]["content"][0]["text"]


def test_a_tool_line_names_an_attribute_only_edit():
    from html_ppt_editor.agent import _tool_input

    line = _tool_input({"edits": [{"old": "<h2>제목</h2>", "new": '<h2 style="color:red">제목</h2>'}]})
    assert line == "1곳: '제목' → '제목' (꾸밈·속성만 바뀜)"
    assert "꾸밈" not in _tool_input({"edits": [{"old": "<h2>제목</h2>", "new": "<h2>새 제목</h2>"}]})


def test_html_check_names_slides_it_could_not_measure(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path, check_wait=0.3)

    async def go():
        queue = agent.bus.subscribe(doc)
        store.patch(doc, check={"v": 0, "errors": [], "failed": [], "overflow": [], "unmeasured": [3, 4]})
        await agent.send(doc, "넘치는 장 있어?")
        await agent.tasks[doc]
        agent.bus.unsubscribe(doc, queue)

    scripts.append([("tool", "html_check", {}), ("result", 0.0)])
    asyncio.run(go())
    text = log["results"][0]["content"][0]["text"]
    assert (
        "넘친 장: 없음(잰 장 가운데)" in text
        and "재지 못한 장(화면에 아직 보이지 않음): 3번째, 4번째" in text
    )


def test_cutting_the_end_of_a_long_text_is_not_called_formatting_only():
    from html_ppt_editor.agent import _tool_input

    long_text = "가나다라마바사. " * 60
    assert "꾸밈" not in _tool_input(
        {"edits": [{"old": f"<p>{long_text}</p>", "new": f"<p>{long_text[:300]}</p>"}]}
    )


def test_diff_of_a_claude_version_names_the_changed_lines_with_data_blobs_folded(tmp_path):
    store, doc, agent, scripts, log = _setup(tmp_path)
    blob_line = next(ln for ln in CARD.splitlines() if BASE64_RUN.search(ln))
    first = blob_line.strip()[:30]
    scripts.append(
        [
            ("init", "sess-1"),
            (
                "tool",
                "html_edit",
                {"edits": [{"old": "석 달 연속<br>늘었습니다", "new": "석 달 연속<br>올랐습니다"}]},
            ),
            ("result", 0.01),
        ]
    )
    _run_turn(agent, doc, "제목 바꿔줘")
    version = next(e for e in store.events(doc) if e["type"] == "version")
    assert version["diff"] == [
        {
            "at": version["diff"][0]["at"],
            "old": [next(ln for ln in CARD.splitlines() if "늘었습니다" in ln)],
            "new": [
                next(ln for ln in CARD.splitlines() if "늘었습니다" in ln).replace("늘었습니다", "올랐습니다")
            ],
        }
    ]
    # a change on the line that holds a data: blob shows its placeholder, never the base64
    view = htmldoc.source_view(CARD)
    holder = next(ln for ln in view.splitlines() if "⟦DATA#" in ln)
    old = holder[holder.index("⟦") - 5 : holder.index("⟦")] if holder.index("⟦") >= 5 else first
    hunks = htmldoc.line_diff(CARD, CARD.replace(blob_line, blob_line.replace(old, old + " ", 1)))
    assert hunks and all(not BASE64_RUN.search(ln) for h in hunks for ln in h["old"] + h["new"])
    assert any("⟦DATA#" in ln for h in hunks for ln in h["new"])


KEY = "sk-ant-api03-" + "A1b2C3d4" * 6
LOGIN_TOKEN = "sk-ant-oat01-" + "A1b2C3d4" * 6


def test_a_server_that_asks_for_keys_calls_claude_only_with_the_persons_key(tmp_path, monkeypatch):
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", LOGIN_TOKEN)
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "machine-token")
    store, doc, agent, scripts, log = _setup(tmp_path, ask_key=True)
    for missing in (None, "", "  ", "too-short", "has a space " + KEY, "sk-ant-admin01-" + "A1b2C3d4" * 6):
        with pytest.raises(AgentError, match="API 키를 넣어"):
            asyncio.run(agent.send(doc, "제목 바꿔줘", api_key=missing))
    assert store.events(doc) == [] and store.get(doc)["status"] == "idle"  # nothing was started
    scripts.append([("init", "sess-t"), ("text", "네."), ("result", 0.01, "sess-t")])
    _run_turn(agent, doc, "제목 바꿔줘", api_key=" " + KEY + "\n")
    env = log["options"].env
    assert env["ANTHROPIC_API_KEY"] == KEY  # not this server's key, nor any login of this machine:
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "" and env["ANTHROPIC_AUTH_TOKEN"] == ""
    config = Path(env["CLAUDE_CONFIG_DIR"])  # the CLI looks in a folder of its own
    assert config == tmp_path / "claude-config" and config.is_dir() and config.stat().st_mode & 0o077 == 0
    assert store.get(doc)["status"] == "idle"
    for path in tmp_path.rglob("*"):  # the key is written nowhere
        if path.is_file():
            assert KEY.encode() not in path.read_bytes(), path


def test_a_claude_login_token_is_refused(tmp_path):
    store, doc, agent, _, _ = _setup(tmp_path, ask_key=True)
    with pytest.raises(AgentError, match="로그인 토큰은 받지 않습니다") as refused:
        asyncio.run(agent.send(doc, "제목 바꿔줘", api_key=LOGIN_TOKEN))
    assert LOGIN_TOKEN not in str(refused.value) and store.events(doc) == []


def test_a_refused_key_is_explained_without_showing_it(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path, ask_key=True)
    scripts.append([("error", "authentication_failed", f"Invalid API key: {KEY}"), ("result", 0.0)])
    _run_turn(agent, doc, "제목 바꿔줘", api_key=KEY)
    errors = [e for e in store.events(doc) if e["type"] == "error"]
    assert store.get(doc)["status"] == "failed" and "이 API 키를 받지 않았습니다" in errors[0]["text"]
    scripts.append([("raise", RuntimeError(f"boom {KEY}"))])
    _run_turn(agent, doc, "다시", api_key=KEY)
    errors = [e for e in store.events(doc) if e["type"] == "error"]
    assert KEY not in errors[-1]["text"] and "(API 키)" in errors[-1]["text"]


def test_a_server_with_a_key_of_its_own_uses_it_and_no_login(tmp_path, monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-api03-own")
    monkeypatch.setenv("CLAUDE_CODE_OAUTH_TOKEN", LOGIN_TOKEN)
    store, doc, agent, scripts, log = _setup(tmp_path)
    scripts.append([("result", 0.01)])
    _run_turn(agent, doc, "제목 바꿔줘", api_key=KEY)
    env = log["options"].env
    assert not agent.ask_key and env["ANTHROPIC_API_KEY"] == "sk-ant-api03-own"
    assert env["CLAUDE_CODE_OAUTH_TOKEN"] == "" and env["CLAUDE_CONFIG_DIR"] == str(tmp_path / "claude-config")


def test_a_server_without_a_key_asks_for_one(tmp_path, monkeypatch):
    monkeypatch.delenv("ANTHROPIC_API_KEY")
    store, doc, agent, _, _ = _setup(tmp_path)
    assert agent.ask_key
    with pytest.raises(AgentError, match="API 키를 넣어"):
        asyncio.run(agent.send(doc, "제목 바꿔줘"))


def test_claudes_records_are_forgotten_in_the_data_folder(tmp_path):
    store, doc, agent, scripts, _ = _setup(tmp_path, ask_key=True)
    scripts.append([("init", "sess-a"), ("result", 0.0, "sess-a")])
    _run_turn(agent, doc, "hi", api_key=KEY)
    projects = tmp_path / "claude-config" / "projects" / "-work"
    projects.mkdir(parents=True)
    (projects / "sess-a.jsonl").write_text("{}")
    (projects / "other.jsonl").write_text("{}")
    assert [p.name for p in agent.delete(doc)] == ["sess-a.jsonl"]
    assert [p.name for p in projects.iterdir()] == ["other.jsonl"]
