"""Claude Code in the side panel (terminal.py), without docker: who may reach it, what may leave the room, and a turn's record."""

import asyncio

import pytest
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from html_ppt_editor.__main__ import main
from html_ppt_editor.web import create_app

pytest.importorskip("fcntl")  # (the terminal needs a POSIX system; the rest of the editor does not)
from html_ppt_editor import terminal  # noqa: E402

ORIGIN = {"origin": "http://127.0.0.1", "host": "127.0.0.1"}
PAGE = "<!doctype html><html><body><h1>큰 제목</h1><p>글</p></body></html>"


@pytest.fixture
def app(tmp_path):
    return create_app(tmp_path, node=None, terminal=True)


def _upload(client) -> str:
    r = client.post("/docs", files={"file": ("a.html", PAGE.encode())}, headers=ORIGIN, follow_redirects=False)
    return r.headers["location"].rsplit("/", 1)[1]


def test_the_page_shows_the_terminal_instead_of_the_request_box(app):
    client = TestClient(app, base_url="http://127.0.0.1")
    doc = _upload(client)
    page = client.get(f"/docs/{doc}").text
    assert "data-terminal" in page and "data-api-key" not in page
    assert client.post(f"/docs/{doc}/send", json={"text": "hi"}, headers=ORIGIN).status_code == 400


def test_without_the_option_there_is_no_terminal(tmp_path):
    client = TestClient(create_app(tmp_path, node=None), base_url="http://127.0.0.1")
    doc = _upload(client)
    assert "data-terminal" not in client.get(f"/docs/{doc}").text
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/docs/{doc}/terminal", headers=ORIGIN):
        pass


@pytest.mark.parametrize(
    "headers",
    [
        {"host": "127.0.0.1"},  # no Origin: not a page of ours
        {"host": "127.0.0.1", "origin": "null"},  # the uploaded document, in its sandbox
        {"host": "127.0.0.1", "origin": "http://elsewhere.example"},
        {"host": "elsewhere.example", "origin": "http://elsewhere.example"},  # a name pointed at this machine
    ],
)
def test_only_the_editors_own_page_opens_a_terminal(app, headers):
    client = TestClient(app, base_url="http://127.0.0.1")
    doc = _upload(client)
    with pytest.raises(WebSocketDisconnect), client.websocket_connect(f"/docs/{doc}/terminal", headers=headers):
        pass


def test_it_is_not_opened_beyond_this_machine():
    with pytest.raises(SystemExit):
        main(["--terminal", "--host", "0.0.0.0"])


def test_the_way_out_leads_to_anthropic_only(tmp_path):
    async def ask(line: str) -> bytes:
        server = await asyncio.start_unix_server(terminal.way_out, tmp_path / "out.sock")
        try:
            reader, writer = await asyncio.open_unix_connection(tmp_path / "out.sock")
            writer.write(f"{line}\r\nHost: x\r\n\r\n".encode())
            answer = await asyncio.wait_for(reader.readline(), 5)
            writer.close()
            return answer
        finally:
            server.close()

    for line in (
        "CONNECT example.com:443 HTTP/1.1",
        "CONNECT 10.0.0.5:8000 HTTP/1.1",
        "CONNECT api.anthropic.com:22 HTTP/1.1",
        "CONNECT api.anthropic.com.example.com:443 HTTP/1.1",
        "GET http://169.254.169.254/ HTTP/1.1",
    ):
        assert b"403" in asyncio.run(ask(line)), line


def test_a_turn_is_recorded_and_undone_in_one_step(app):
    client = TestClient(app, base_url="http://127.0.0.1")
    doc = _upload(client)
    agent = app.state.agent
    store = agent.store
    session = terminal.Session(terminal.Terminal(agent), doc)

    context = session.hook({"hook_event_name": "UserPromptSubmit", "prompt": "제목 줄여줘"})
    assert "[지금 문서의 개요]" in context and store.get(doc)["status"] == "running"
    edit = {t.name: t for t in agent.tools(doc, lambda: store.get(doc)["turn"])}["html_edit"]
    for old, new in (("큰 제목", "제목"), ("<p>글", "<p>말")):
        asyncio.run(edit.handler({"edits": [{"old": old, "new": new}]}))
    session.hook({"hook_event_name": "Stop"})
    assert store.get(doc)["status"] == "idle"
    assert [h["turn"] for h in store.get(doc)["hist"]] == [0, 1, 1]
    client.post(f"/docs/{doc}/undo", headers=ORIGIN)
    assert store.current(doc) == PAGE

    assert "되돌림" in session.hook({"hook_event_name": "UserPromptSubmit", "prompt": "다시"})
    session.hook({"hook_event_name": "Interrupt"})
    assert store.get(doc)["status"] == "stopped"
    session.hook({"hook_event_name": "SessionEnd"})  # nothing runs: nothing to say
    assert [e["type"] for e in store.events(doc)][-2:] == ["stopped", "done"]


def test_a_long_outline_is_cut_to_what_claude_code_passes_on(app, monkeypatch):
    client = TestClient(app, base_url="http://127.0.0.1")
    doc = _upload(client)
    monkeypatch.setattr(app.state.agent, "request_text", lambda *a: ("가" * 20_000, ""))
    session = terminal.Session(terminal.Terminal(app.state.agent), doc)
    assert len(session.begin_turn("hi")) < 10_000
