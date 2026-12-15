"""Real Claude, end to end, without the browser: four requests on the made-up card deck (it has data: blobs).

  1. "3번째 장 제목의 '늘었습니다'를 '올랐습니다'로"   -> only that title's line changes
  2. "방금 바꾼 제목을 한 줄로 더 짧게"                  -> the same line changes again, nothing else
  3. "카드는 모두 몇 장이야?"                            -> an answer, no new version
  4. (a new process, like a restarted server) "처음에 바꾸기 전의 제목 문구로 되돌려줘" -> the original title,
     which only the continued conversation (SDK session) knows
  5. the conversation record is gone (as after moving the data folder) -> the request still works, in a new
     conversation, and the record says so
  6. deleting the document removes the claude CLI's records of its conversations

Needs ANTHROPIC_API_KEY. Costs a few cents. Exit code 0 when every check holds.
usage: uv run python scripts/smoke_claude.py [--model claude-sonnet-5-5] [--out results.json]
"""

import argparse
import asyncio
import json
import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

from html_ppt_editor.agent import Agent, Bus
from html_ppt_editor.store import Store

ROOT = Path(__file__).resolve().parent.parent
DECK = ROOT / "tests" / "fixtures" / "cardnews.html"
TITLE = "<h2>석 달 연속<br>늘었습니다</h2>"


def changed_lines(a: str, b: str) -> list[int]:
    la, lb = a.split("\n"), b.split("\n")
    if len(la) != len(lb):
        return [-1]
    return [i + 1 for i, (x, y) in enumerate(zip(la, lb, strict=True)) if x != y]


async def turn(agent: Agent, store: Store, doc: str, text: str, model: str) -> dict:
    started = time.monotonic()
    await agent.send(doc, text, model=model)
    await agent.tasks[doc]
    meta = store.get(doc)
    events = store.events(doc)
    last_user = max(e["n"] for e in events if e["type"] == "user")
    after = [e for e in events if e["n"] > last_user]
    return {
        "request": text,
        "secs": round(time.monotonic() - started, 1),
        "version": store.version(meta),
        "status": meta["status"],
        "cost_total": meta["cost_usd"],
        "tools": [f"{e['name']}({e['input']})" for e in after if e["type"] == "tool"],
        "reply": " ".join(e["text"] for e in after if e["type"] == "text")[-400:],
        "errors": [e["text"] for e in after if e["type"] == "error"],
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default="claude-sonnet-5-5")
    parser.add_argument("--out", default="")
    parser.add_argument("--continue-in", nargs=2, metavar=("DATA", "DOC"), help=argparse.SUPPRESS)
    args = parser.parse_args()
    if not os.environ.get("ANTHROPIC_API_KEY", "").strip():
        print("ANTHROPIC_API_KEY 를 설정하고 다시 실행하세요.", file=sys.stderr)
        return 2

    if args.continue_in:  # step 4, in its own process
        data, doc = args.continue_in
        store = Store(Path(data))
        result = asyncio.run(
            turn(Agent(store, Bus()), store, doc, "처음에 바꾸기 전의 그 제목 문구로 되돌려줘.", args.model)
        )
        result["title_now"] = next(
            line.strip() for line in store.current(doc).split("\n") if "석 달 연속" in line
        )
        print(json.dumps(result, ensure_ascii=False))
        return 0

    original = DECK.read_text(encoding="utf-8")
    title_line = next(i + 1 for i, line in enumerate(original.split("\n")) if TITLE in line)
    checks: list[tuple[str, bool]] = []
    with tempfile.TemporaryDirectory() as data:
        store = Store(Path(data))
        doc = store.create(
            name="cardnews.html",
            kind="html",
            main="cardnews.html",
            encoding="utf-8",
            bom=False,
            text=original,
            original=original.encode(),
        )["id"]
        agent = Agent(store, Bus())

        async def first_three():
            out = []
            out.append(
                await turn(
                    agent, store, doc, "3번째 장 제목의 '늘었습니다'를 '올랐습니다'로 바꿔줘.", args.model
                )
            )
            after1 = store.current(doc)
            out.append(await turn(agent, store, doc, "방금 바꾼 제목을 한 줄로 더 짧게 줄여줘.", args.model))
            after2 = store.current(doc)
            out.append(
                await turn(agent, store, doc, "카드는 모두 몇 장이야? 고치지 말고 답만 해줘.", args.model)
            )
            return out, after1, after2

        results, after1, after2 = asyncio.run(first_three())
        checks.append(("1: only the title line changed", changed_lines(original, after1) == [title_line]))
        checks.append(("1: it says 올랐습니다", "올랐습니다" in after1.split("\n")[title_line - 1]))
        checks.append(
            (
                "2: still only the title line differs from the original",
                changed_lines(original, after2) == [title_line],
            )
        )
        checks.append(("2: the title changed again", after2 != after1))
        checks.append(("3: no new version for a question", results[2]["version"] == results[1]["version"]))
        checks.append(("3: the answer says 5", "5" in results[2]["reply"]))
        done = subprocess.run(
            [sys.executable, __file__, "--model", args.model, "--continue-in", data, doc],
            capture_output=True, text=True, timeout=600, check=False,
        )  # fmt: skip
        if done.returncode != 0:
            print(done.stderr[-2000:], file=sys.stderr)
        fourth = (
            json.loads(done.stdout.strip().splitlines()[-1])
            if done.stdout.strip()
            else {"errors": ["no output"]}
        )
        results.append(fourth)
        checks.append(("4: after a restart the original title is back", fourth.get("title_now") == TITLE))
        checks.append(
            (
                "4: and only that line differs (= the original)",
                changed_lines(original, store.current(doc)) == [],
            )
        )
        # 5. the conversation record is gone (a moved data folder): the request still works, in a new conversation
        store.patch(doc, sdk_session="00000000-0000-4000-8000-000000000000")
        fifth = asyncio.run(
            turn(Agent(store, Bus()), store, doc, "카드는 모두 몇 장이야? 고치지 말고 답만 해줘.", args.model)
        )
        results.append(fifth)
        notes = [e for e in store.events(doc) if e["type"] == "note"]
        checks.append(
            (
                "5: a lost conversation is started again and said",
                fifth["status"] == "idle" and len(notes) == 1,
            )
        )
        checks.append(("5: and the answer still says 5", "5" in fifth["reply"]))
        checks.append(("no turn failed", all(not r.get("errors") for r in results)))
        # 6. deleting the document also deletes the claude CLI's records of its conversations
        projects = Path(data) / "claude-config" / "projects"
        sessions = store.get(doc).get("sessions") or []
        before = [p for sid in sessions for p in projects.glob(f"*/{sid}.jsonl")]
        Agent(store, Bus()).delete(doc)
        after = [p for sid in sessions for p in projects.glob(f"*/{sid}.jsonl")]
        checks.append(
            ("6: deleting the document removes Claude's records of it", len(before) >= 2 and not after)
        )

    report = {"model": args.model, "turns": results, "checks": [{"check": c, "ok": ok} for c, ok in checks]}
    text = json.dumps(report, ensure_ascii=False, indent=1)
    if args.out:
        Path(args.out).write_text(text, encoding="utf-8")
    print(text)
    print("SMOKE", "PASS" if all(ok for _, ok in checks) else "FAIL")
    return 0 if all(ok for _, ok in checks) else 1


if __name__ == "__main__":
    sys.exit(main())
