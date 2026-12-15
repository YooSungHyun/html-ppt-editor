"""Claude Code itself in the editor's side panel (`--terminal`): the person signs in to it as themselves.

The editor's own chat (agent.py) is a product built on the Agent SDK and may only be used with API keys. This is the
other way Anthropic allows (https://code.claude.com/docs/en/legal-and-compliance, "Can customers offer Claude Code in
their products?"): the unmodified Claude Code runs here, shown as the terminal program it is, and the person signs in
to it through Anthropic's own flow. This server passes keys and screen output; it reads no login and writes none.

    browser ── web socket ── Terminal ── pty ── docker exec ── claude          (one per open document)
                                │                                 │
                                ├── <doc>.mcp   the document tools (agent.Agent.tools), as an MCP server
                                ├── <doc>.hook  turn begins / ends: the picked element goes in, undo steps are kept
                                └── out.sock    the only way out of the room: a proxy to Anthropic's hosts

A room (container) is one person's: their login and conversations are in its own volume. It has no network at all, only
the socket files mounted at /run/hpe, so neither Claude nor a `!command` typed in it reaches this machine or the
services around it. There is one person for now (`person`): the server refuses to listen beyond this machine with it,
or several people would share one login.
"""

import asyncio
import fcntl
import json
import os
import re
import shutil
import signal
import struct
import tempfile
import termios
import time
from pathlib import Path

from html_ppt_editor.agent import SYSTEM_PROMPT, TOOL_NAMES, Agent
from html_ppt_editor.store import ACTIVE, DOC_ID, StoreError

IMAGE = "hpe-claude"
OUT_HOSTS = frozenset({"api.anthropic.com", "platform.claude.com", "claude.ai", "claude.com"})  # on port 443
KEEP = 400_000  # bytes of screen output kept for a page that opens the document again
IDLE = 1800.0  # seconds a terminal nobody looks at goes on
CONTEXT_MAX = 9_000  # characters: Claude Code puts a longer hook answer in a file, which Claude has no tool to read
HOOKS = ("UserPromptSubmit", "Stop", "StopFailure", "Interrupt", "SessionEnd")
ENDED = "\r\n\x1b[2m[Claude Code 가 끝났습니다 — Enter 를 누르면 다시 엽니다]\x1b[0m\r\n"


class TerminalError(Exception):
    """Why the terminal cannot be opened (one line for the person)."""


async def _docker(*args: str, wait: float = 60.0) -> tuple[int, str]:
    proc = await asyncio.create_subprocess_exec(
        "docker", *args, stdin=asyncio.subprocess.DEVNULL, stdout=asyncio.subprocess.PIPE, stderr=asyncio.subprocess.STDOUT
    )  # fmt: skip
    try:
        out, _ = await asyncio.wait_for(proc.communicate(), wait)
    except TimeoutError:
        proc.kill()
        await proc.wait()
        return 1, "docker 가 답하지 않습니다."
    return proc.returncode or 0, out.decode("utf-8", "replace").strip()


# ── the way out ──
async def _pipe(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
        if writer.can_write_eof():
            writer.write_eof()
    except (ConnectionError, OSError):
        pass


async def way_out(reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """One proxy connection from a room: CONNECT to one of Anthropic's hosts, and nothing else. What goes through is
    TLS between Claude Code and Anthropic; it is passed on unread."""
    out_writer = None
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 20)
        method, target, *_ = head.split(b"\r\n", 1)[0].decode("latin-1").split(" ")
        host, _, port = target.rpartition(":")
        if method != "CONNECT" or host.lower() not in OUT_HOSTS or port != "443":
            writer.write(b"HTTP/1.1 403 Forbidden\r\nContent-Length: 0\r\nConnection: close\r\n\r\n")
            await writer.drain()
            return
        out_reader, out_writer = await asyncio.wait_for(asyncio.open_connection(host, 443), 20)
        writer.write(b"HTTP/1.1 200 Connection established\r\n\r\n")
        await writer.drain()
        await asyncio.gather(_pipe(reader, out_writer), _pipe(out_reader, writer))
    except (TimeoutError, ConnectionError, OSError, ValueError, asyncio.IncompleteReadError, asyncio.LimitOverrunError):
        pass
    finally:
        for w in (out_writer, writer):
            if w is not None:
                w.close()


# ── the document tools over a socket ──
async def serve_tools(server, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
    """An MCP server on one connection: JSON-RPC, one message a line (what `socat STDIO` in the room makes of stdio)."""
    import anyio
    from mcp import types
    from mcp.shared.message import SessionMessage

    to_server, incoming = anyio.create_memory_object_stream(0)
    outgoing, from_server = anyio.create_memory_object_stream(0)

    async def read():
        async with to_server:
            while line := await reader.readline():
                try:
                    message = types.jsonrpc_message_adapter.validate_json(line, by_name=False)
                except ValueError as e:
                    await to_server.send(e)
                    continue
                await to_server.send(SessionMessage(message))

    async def write():
        async with from_server:
            async for item in from_server:
                writer.write(item.message.model_dump_json(by_alias=True, exclude_unset=True).encode() + b"\n")
                await writer.drain()

    try:
        async with anyio.create_task_group() as tasks:
            tasks.start_soon(read)
            tasks.start_soon(write)
            await server.run(incoming, outgoing, server.create_initialization_options())
            tasks.cancel_scope.cancel()
    except* (ConnectionError, OSError, anyio.ClosedResourceError, anyio.BrokenResourceError):
        pass
    finally:
        writer.close()


class Session:
    """Claude Code running on one document, and the pages that show it."""

    def __init__(self, terminal: "Terminal", doc_id: str):
        self.terminal, self.doc_id = terminal, doc_id
        self.pages: set[asyncio.Queue] = set()
        self.kept = bytearray()
        self.picked: dict | None = None  # the element picked on the page that typed last
        self.size = (80, 24)
        self.fd: int | None = None
        self.proc: asyncio.subprocess.Process | None = None
        self.sockets: list[asyncio.Server] = []
        self.began = 0.0
        self.left = 0.0  # when the last page went
        self.opening = asyncio.Lock()

    @property
    def alive(self) -> bool:
        return self.fd is not None

    async def open(self) -> None:
        async with self.opening:
            if self.alive:
                return
            term = self.terminal
            await term.room()
            if not self.sockets:
                await self._listen()
            master, slave = os.openpty()
            try:
                self._winsize(slave)
                self.proc = await asyncio.create_subprocess_exec(
                    "docker", "exec", "-it", "-e", f"HPE_DOC={self.doc_id}", "-e", "TERM=xterm-256color",
                    "-e", "COLORTERM=truecolor", term.name, "/opt/room/session.sh", *term.options(self.doc_id),
                    stdin=slave, stdout=slave, stderr=slave, start_new_session=True,
                )  # fmt: skip
            except BaseException:
                os.close(master)
                raise
            finally:
                os.close(slave)
            os.set_blocking(master, False)
            self.fd = master
            asyncio.get_running_loop().add_reader(master, self._read)

    async def _listen(self) -> None:
        from claude_agent_sdk import create_sdk_mcp_server

        agent, doc_id = self.terminal.agent, self.doc_id

        def turn() -> int:
            return int(agent.store.get(doc_id).get("turn") or 0)

        async def tools(reader, writer):
            # (a server of its own for each connection: /mcp → reconnect makes another one)
            await serve_tools(create_sdk_mcp_server("doc", tools=agent.tools(doc_id, turn))["instance"], reader, writer)

        async def hook(reader, writer):
            try:
                event = json.loads(await asyncio.wait_for(reader.read(-1), 20))
                writer.write(self.hook(event).encode())
                await writer.drain()
            except (TimeoutError, ValueError, ConnectionError, OSError, StoreError):
                pass  # (a hook that says nothing: the turn goes on without it)
            finally:
                writer.close()

        for kind, handler, limit in (("mcp", tools, 2**26), ("hook", hook, 2**20)):
            path = self.terminal.run / f"{doc_id}.{kind}"
            path.unlink(missing_ok=True)
            self.sockets.append(await asyncio.start_unix_server(handler, path, limit=limit))

    # ── the screen and the keys ──
    def _read(self) -> None:
        try:
            data = os.read(self.fd, 65536)
        except BlockingIOError:
            return
        except OSError:  # (EIO: the program at the other end is gone)
            data = b""
        if not data:
            self._gone()
            data = ENDED.encode()
        self.kept += data
        if len(self.kept) > KEEP:
            del self.kept[: len(self.kept) - KEEP]
        for page in self.pages:
            page.put_nowait(data)

    def _gone(self) -> None:
        if self.fd is not None:
            asyncio.get_running_loop().remove_reader(self.fd)
            os.close(self.fd)
            self.fd = None
        try:
            self.end_turn("stopped", "Claude Code 가 끝나 그 요청은 멈췄습니다. 그때까지 고친 것은 판으로 남아 있습니다.")
        except StoreError:
            pass  # the document was deleted

    async def keys(self, data: str) -> None:
        if not self.alive:
            if "\r" in data:
                await self.open()
            return
        raw = data.encode("utf-8", "replace")
        while raw and self.fd is not None:
            try:
                raw = raw[os.write(self.fd, raw) :]
            except BlockingIOError:
                await asyncio.sleep(0.005)
            except OSError:
                return

    def _winsize(self, fd: int) -> None:
        cols, rows = self.size
        fcntl.ioctl(fd, termios.TIOCSWINSZ, struct.pack("HHHH", rows, cols, 0, 0))

    def resize(self, cols: int, rows: int) -> None:
        self.size = (max(20, min(cols, 400)), max(5, min(rows, 200)))
        if self.fd is not None:
            self._winsize(self.fd)
            if self.proc and self.proc.returncode is None:
                self.proc.send_signal(signal.SIGWINCH)  # (the pty is not its controlling terminal, so it is told)

    async def close(self) -> None:
        """End Claude Code (its conversation is kept in the room) and the sockets of this document."""
        if self.alive:
            # killing `docker exec` alone would leave the program running in the room
            await _docker("exec", self.terminal.name, "sh", "-c", f'kill -HUP "$(cat /tmp/{self.doc_id}.pid)"', wait=10)
        if self.proc and self.proc.returncode is None:
            try:
                await asyncio.wait_for(self.proc.wait(), 5)
            except TimeoutError:
                self.proc.kill()
        if self.alive:
            self._gone()
        for server in self.sockets:
            server.close()
        self.sockets.clear()
        for kind in ("mcp", "hook"):
            (self.terminal.run / f"{self.doc_id}.{kind}").unlink(missing_ok=True)

    # ── turns (the same record as the editor's own chat keeps) ──
    def hook(self, event: dict) -> str:
        """What Claude Code tells at the edges of a turn → what it is answered (for a request: context for Claude)."""
        name = event.get("hook_event_name")
        if name == "UserPromptSubmit":
            return self.begin_turn(str(event.get("prompt") or ""))
        if name == "Stop":
            self.end_turn("idle")
        elif name == "StopFailure":
            why = str(event.get("last_assistant_message") or event.get("error_details") or event.get("error") or "")[:300]
            self.end_turn("failed", f"Claude 가 오류를 냈습니다: {why}")
        elif name in ("Interrupt", "SessionEnd"):
            self.end_turn("stopped", "멈췄습니다. 그때까지 고친 것은 판으로 남아 있고 되돌릴 수 있습니다.")
        return ""

    def begin_turn(self, text: str) -> str:
        agent, store = self.terminal.agent, self.terminal.agent.store
        context, shown = agent.request_text(self.doc_id, "", self.picked)
        turn = int(store.get(self.doc_id).get("turn") or 0) + 1
        told = agent.log(
            self.doc_id, {"type": "user", "text": text[:8000], "picked": shown, "model": "", "turn": turn}
        )
        store.patch(self.doc_id, status="running", turn=turn, told=told["n"])
        agent.bus.publish(self.doc_id, {"type": "status", "status": "running"})
        self.began = time.monotonic()
        context = context.strip()
        if len(context) > CONTEXT_MAX:
            context = context[:CONTEXT_MAX] + "\n…(개요가 길어 줄였습니다 — 나머지는 html_outline 으로 봅니다)"
        return context

    def end_turn(self, final: str, text: str = "") -> None:
        agent, store = self.terminal.agent, self.terminal.agent.store
        meta = store.get(self.doc_id)
        if meta["status"] not in ACTIVE:
            return
        turn = meta["turn"]
        if text:
            agent.log(self.doc_id, {"type": "error" if final == "failed" else "stopped", "text": text, "turn": turn})
        meta = store.patch(self.doc_id, status=final)
        agent.log(self.doc_id, {
            "type": "done", "turn": turn, "secs": round(time.monotonic() - self.began, 1), "status": final,
            "cost_usd": meta.get("cost_usd"), "can": store.can(meta), "v": store.version(meta),
        })  # fmt: skip


class Terminal:
    """The person's room and the sessions in it."""

    def __init__(self, agent: Agent, person: str = "me", image: str = IMAGE, env: dict[str, str] | None = None):
        if not re.fullmatch(r"[a-z0-9-]{1,40}", person):
            raise ValueError(person)
        self.agent, self.image, self.env = agent, image, env or {}
        self.name = self.volume = f"hpe-room-{person}"
        self.sessions: dict[str, Session] = {}
        self.run: Path | None = None
        self.out: asyncio.Server | None = None
        self.entering = asyncio.Lock()
        self.sweeper: asyncio.Task | None = None

    def options(self, doc_id: str) -> list[str]:
        """Claude Code's own options: the document tools and nothing else, our guide after its own system prompt."""
        tools = {"command": "socat", "args": ["-t", "5", "STDIO", f"UNIX-CONNECT:/run/hpe/{doc_id}.mcp"]}
        hook = [{"hooks": [{"type": "command", "command": "/opt/room/hook.sh", "timeout": 30}]}]
        return [
            "--tools", "", "--strict-mcp-config", "--mcp-config", json.dumps({"mcpServers": {"doc": tools}}),
            "--allowedTools", ",".join(TOOL_NAMES), "--settings", json.dumps({"hooks": dict.fromkeys(HOOKS, hook)}),
            "--permission-mode", "manual", "--append-system-prompt", SYSTEM_PROMPT,
        ]  # fmt: skip

    async def room(self) -> None:
        """Make sure the person's room is up. The first time after a start it is made anew (its volume stays)."""
        async with self.entering:
            if self.run is not None:
                code, out = await _docker("inspect", "-f", "{{.State.Running}}", self.name)
                if code == 0 and out == "true":
                    return
            if shutil.which("docker") is None:
                raise TerminalError("이 서버에 docker 가 없습니다.")
            code, _ = await _docker("image", "inspect", self.image)
            if code:
                raise TerminalError("Claude Code 이미지가 없습니다 — docker build -t hpe-claude docker/claude 로 만드세요.")
            if self.run is None:
                self.run = Path(tempfile.mkdtemp(prefix="hpe-"))  # (0700; short, for the 107-byte limit on socket paths)
                self.out = await asyncio.start_unix_server(way_out, self.run / "out.sock")
                self.sweeper = asyncio.create_task(self._sweep())
            await _docker("rm", "-f", self.name)
            env = [part for key, value in self.env.items() for part in ("-e", f"{key}={value}")]
            code, out = await _docker(
                "run", "-d", "--init", "--name", self.name, "--network", "none", "--read-only", "--tmpfs", "/tmp:size=256m",
                "--cap-drop", "ALL", "--security-opt", "no-new-privileges", "--memory", "3g", "--pids-limit", "400",
                "-v", f"{self.volume}:/home/person", "-v", f"{self.run}:/run/hpe", *env, self.image,
            )  # fmt: skip
            if code:
                raise TerminalError(f"Claude Code 방을 열지 못했습니다: {out[-300:]}")

    def session(self, doc_id: str) -> Session:
        self.agent.store.get(doc_id)  # (refused for a document that is not there)
        return self.sessions.setdefault(doc_id, Session(self, doc_id))

    async def forget(self, doc_id: str) -> None:
        """The document is deleted: so are Claude's records of the conversation on it, in the room."""
        session = self.sessions.pop(doc_id, None)
        if session:
            await session.close()
        if DOC_ID.fullmatch(doc_id):
            try:
                await self.room()  # (its records are in the volume also when nothing has been opened since the start)
            except TerminalError:
                return
            await _docker(
                "exec", self.name, "sh", "-c", f'rm -rf "$HOME/docs/{doc_id}" "$HOME/.claude/projects/"*"-docs-{doc_id}"'
            )

    async def _sweep(self) -> None:
        while True:
            await asyncio.sleep(60)
            for doc_id, session in list(self.sessions.items()):
                if not session.pages and session.alive and time.monotonic() - session.left > IDLE:
                    if self.agent.store.get(doc_id)["status"] not in ACTIVE:
                        self.sessions.pop(doc_id, None)
                        await session.close()

    async def close(self) -> None:
        if self.sweeper:
            self.sweeper.cancel()
        for session in list(self.sessions.values()):
            await session.close()
        self.sessions.clear()
        if self.out:
            self.out.close()
        if self.run is not None:
            await _docker("rm", "-f", self.name)
            shutil.rmtree(self.run, ignore_errors=True)
            self.run = None

    # ── one page ──
    async def page(self, socket, doc_id: str) -> None:
        """Show the document's terminal on a page (an accepted web socket) until the page goes.
        From the page: {"t":"size",cols,rows}, {"t":"keys",d}, {"t":"pick",picked}. To the page: screen output."""
        from starlette.websockets import WebSocketDisconnect

        session = self.session(doc_id)
        screen: asyncio.Queue = asyncio.Queue()

        async def show():
            while True:
                await socket.send_bytes(await screen.get())

        showing = asyncio.create_task(show())
        try:
            first = await socket.receive_json()
            session.resize(int(first["cols"]), int(first["rows"]))
            if session.kept:
                screen.put_nowait(bytes(session.kept))
            session.pages.add(screen)
            if not session.alive:
                await session.open()
            while True:
                said = await socket.receive_json()
                if said.get("t") == "keys":
                    await session.keys(str(said.get("d") or ""))
                elif said.get("t") == "size":
                    session.resize(int(said["cols"]), int(said["rows"]))
                elif said.get("t") == "pick":
                    session.picked = said["picked"] if isinstance(said.get("picked"), dict) else None
        except TerminalError as e:
            await socket.send_bytes(f"\x1b[31m{e}\x1b[0m\r\n".encode())
            await socket.close()
        except (WebSocketDisconnect, RuntimeError, KeyError, ValueError, TypeError):
            pass
        finally:
            showing.cancel()
            session.pages.discard(screen)
            session.left = time.monotonic()
