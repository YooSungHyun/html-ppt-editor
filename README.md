<h1 align="center">html-ppt-editor</h1>

<p align="center">
  HTML 슬라이드를 화면에서 바로 고치고, 나머지는 Claude에게 말로 시키는 편집기
</p>

<p align="center">
  <a href="LICENSE"><img alt="License: Apache-2.0" src="https://img.shields.io/badge/license-Apache--2.0-blue.svg"></a>
  <img alt="Python 3.12+" src="https://img.shields.io/badge/python-3.12%2B-3776AB.svg?logo=python&logoColor=white">
  <img alt="Built with Claude Agent SDK" src="https://img.shields.io/badge/built%20with-Claude%20Agent%20SDK-D97757.svg">
</p>

<p align="center">
  <a href="#빠른-시작">빠른 시작</a> ·
  <a href="docs/guide.md">사용 안내</a> ·
  <a href="docs/deploy.md">서버로 열기</a> ·
  <a href="docs/architecture.md">동작 원리</a>
</p>

<p align="center">
  <img src="docs/images/demo.gif" alt="HTML 파일을 올려 제목을 고치고, 글을 끌어 옮기고, Claude에게 지표를 하나 더 넣어 달라고 한 뒤 내려받는 모습" width="100%">
</p>

HTML로 만든 슬라이드·카드뉴스·웹페이지를 올려서 고치고, 올린 형식 그대로 내려받습니다. 고친 자리만 바뀌고 나머지 원본은 바이트 하나 달라지지 않습니다.

## 주요 기능

- **화면에서 바로 편집**: 글을 누르면 그 자리에서 쓰고, 요소는 파워포인트처럼 끌어서 옮기고 크기를 바꿉니다.
- **Claude와 대화로 편집**: "3번째 장 제목을 더 짧게", "이거 지워줘"처럼 말하면 그 부분만 고치고 전후를 보여 줍니다.
- **원본 보존**: 인코딩(UTF-8·EUC-KR), 줄바꿈, 손대지 않은 코드를 그대로 둡니다.
- **슬라이드 덱 지원**: 화살표로 장을 넘깁니다. 편집하려고 누른 클릭에 장이 넘어가지 않습니다.
- **SVG 차트 편집**: 차트 안의 글자·도형·선을 하나씩 골라 고칩니다.
- **되돌리기와 버전**: Claude의 요청 하나, 손으로 고친 것 하나가 각각 한 단계입니다.
- **소스 편집**: HTML 탭에서 코드를 직접 고칠 수 있습니다.
- **격리된 미리보기**: 올린 문서의 스크립트는 sandbox 안에서만 돕니다.

## 빠른 시작

[uv](https://docs.astral.sh/uv/getting-started/installation/)가 필요합니다. Python은 uv가 알아서 받습니다.

```bash
git clone https://github.com/YooSungHyun/html-ppt-editor.git
cd html-ppt-editor
uv run html-ppt-editor
```

브라우저에서 http://127.0.0.1:8000 을 열고 HTML 파일을 끌어다 놓으세요. 시험해 볼 파일은 [`examples/`](examples)에 있습니다.

Claude에게 요청하려면 [Claude Console](https://platform.claude.com/settings/keys)에서 만든 Anthropic API 키가 필요합니다. 손으로만 고칠 때는 없어도 됩니다. 키는 둘 중 편한 방법으로 넣습니다.

- 편집 화면의 **API 키** 칸에 넣습니다. 키는 그 브라우저에만 저장됩니다.
- 서버를 띄우기 전에 환경 변수 `ANTHROPIC_API_KEY`로 설정합니다.

요청 비용은 그 키의 계정에 청구됩니다. 요청 하나의 상한은 3달러이고 `--budget`으로 바꿉니다.

API 키 대신 본인 Claude 구독으로 쓰려면 [Claude Code 터미널](docs/deploy.md#claude-code-터미널로-쓰기)로 띄우세요.

## 사용법

1. `.html` 파일을 올립니다. 그림과 스타일 파일이 따로 있으면 `.zip`으로 묶어 올립니다.
2. 왼쪽 화면에서 직접 고치거나, 오른쪽 칸에 고칠 내용을 적어 보냅니다. 요소를 고른 채 보내면 "이거"라고 가리킬 수 있습니다.
3. **내려받기**를 누르면 올린 형식 그대로 받습니다.

단축키, 표·그림·속성 편집, 할 수 없는 일은 [사용 안내](docs/guide.md)에 정리했습니다.

## 여럿이 함께 쓰기

`--ask-key`로 띄우면 각자 자기 API 키를 넣어 씁니다. 키가 없어도 손으로 고치고 내려받을 수 있습니다.

> [!WARNING]
> 이 서버에는 로그인 기능이 없습니다. 밖에 열 때는 비밀번호를 거는 프록시 뒤에 두세요. 방법은 [서버로 열기](docs/deploy.md)에 있습니다.

## 문서

| 문서 | 내용 |
|---|---|
| [사용 안내](docs/guide.md) | 편집 화면의 기능과 단축키, 한계 |
| [서버로 열기](docs/deploy.md) | 실행 옵션, SSH 터널, 여럿이 쓰는 서버 |
| [동작 원리](docs/architecture.md) | 구조, 원본을 고치는 방식, 저장과 격리 |
| [조사 기록](docs/research.md) | GrapesJS·Froala 등과 비교해 잰 결과와 설계 근거 |

## 개발

```bash
uv run pytest -q
uv run ruff check .
uv run python scripts/ui_check.py --out /tmp/ui-check --no-claude   # 실제 브라우저로 화면 검사
```

버그 제보와 제안은 [Issues](https://github.com/YooSungHyun/html-ppt-editor/issues)에 남겨 주세요.

## 라이선스

[Apache License 2.0](LICENSE)
