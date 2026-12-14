"""Start the editor: `html-ppt-editor` (or `uv run html-ppt-editor --port 8000`)."""

import argparse
import ipaddress
import sys
from pathlib import Path


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="html-ppt-editor", description="올린 HTML 을 Claude 와 대화하며 고치고 내려받는 로컬 웹 서비스"
    )
    parser.add_argument("--host", default="127.0.0.1", help="묶을 주소(기본 127.0.0.1 — 이 컴퓨터에서만)")
    parser.add_argument("--port", type=int, default=8000)
    parser.add_argument("--data", default="data", help="문서·판·대화를 둘 폴더(기본 ./data)")
    parser.add_argument(
        "--budget", type=float, default=3.0, help="요청 하나의 Claude 비용 상한(달러, 기본 3)"
    )
    parser.add_argument(
        "--allow-host", action="append", default=[], metavar="NAME",
        help="이 서버를 열 때 쓸 주소 이름을 더한다(기본: localhost·127.0.0.1·::1 과 --host 의 주소). 여러 번 줄 수 있다",
    )  # fmt: skip
    parser.add_argument(
        "--ask-token", action="store_true",
        help="여럿이 쓰는 서버: Claude 를 이 기계의 로그인이 아니라 쓰는 사람이 화면에 넣은 OAuth 토큰(claude setup-token)으로 부른다",
    )  # fmt: skip
    args = parser.parse_args(argv)

    try:
        loopback = ipaddress.ip_address(args.host).is_loopback
    except ValueError:
        loopback = args.host == "localhost"
    if not loopback and args.ask_token:
        print(
            f"주의: {args.host} 에 닿는 누구나 로그인 없이 문서를 보고 고칠 수 있습니다(Claude 는 각자의 토큰으로만 돕니다). "
            "앞에 비밀번호를 거는 프록시를 두고, 그 프록시만 닿는 주소에 묶으세요(README).",
            file=sys.stderr,
        )
    elif not loopback:
        print(
            f"주의: {args.host} 에 묶으면 이 주소에 닿는 누구나 로그인 없이 이 서버의 Claude 로그인으로 요청을 보낼 수 있습니다. "
            "원격 기계라면 127.0.0.1 로 두고 SSH 터널로 여세요(README).",
            file=sys.stderr,
        )

    import uvicorn

    from html_ppt_editor.web import LOOPBACK, create_app

    if args.host in ("0.0.0.0", "::") and not args.allow_host:
        allowed = (
            None  # bound to every address and no names given: any name is accepted (see the warning above)
        )
    else:
        allowed = frozenset(LOOPBACK | {args.host.strip("[]").lower()} | {h.lower() for h in args.allow_host})
    app = create_app(Path(args.data), budget_usd=args.budget, allowed_hosts=allowed, ask_token=args.ask_token)
    print(f"HTML 대화형 편집기: http://{args.host}:{args.port}/  (데이터: {Path(args.data).resolve()})")
    uvicorn.run(app, host=args.host, port=args.port, log_level="warning")
    return 0


if __name__ == "__main__":
    sys.exit(main())
