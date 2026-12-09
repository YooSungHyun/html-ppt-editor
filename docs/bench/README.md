# 왕복 측정 — 시각 HTML 편집기들과 이 서비스

`docs/research.md` 의 "시각 HTML 편집기 벤치마크" 절에 적은 수치는 모두 이 폴더의 파일에서 왔습니다. 측정일은 2026-12-09, 브라우저는 headless Chromium(playwright 1.62.0)입니다. 입력은 저장소의 지어낸 예시 `tests/fixtures/cardnews.html`(13,224 바이트, 72줄: 스크립트 1개, data: 서체·그림, 각주 표시 `[^1]`)과 그 변형(CRLF, BOM, EUC-KR, 주석·모르는 태그를 더한 것)입니다.

| 폴더 | 무엇을 | 요약 | 다시 돌리기 |
|---|---|---|---|
| `grapesjs/` | GrapesJS 0.23.9 — 불러와서 그대로 내보내기, 설정 3가지 × 입력 2개 | `summary.txt`, `out/*.diff.txt` | `uv run python docs/bench/grapesjs/run_grapesjs.py` (npm 에서 받음) |
| `froala/` | Froala 5.6.1 — `html.set` 뒤 `html.get`, Code View 켰다 끄기, 설정 3가지 | `summary.md`, `results.json`, `diff-*.txt` | `uv run python docs/bench/froala/roundtrip.py` (jsDelivr 에서 받음, 평가판 표시) |
| `interactive/` | Interactive HTML Editor & Renderer(html.mncoleman.com) — 13가지 경우를 그 사이트에서 | `results.jsonl`, `out/diff-*.txt` | `uv run python docs/bench/interactive/roundtrip.py` (그 사이트가 열려 있어야 함) |
| `ours/` | 이 서비스 — 같은 경우를 실제 HTTP API 로(Claude 없이) | `result.json` | `uv run python docs/bench/ours/roundtrip.py` |

스크립트는 잰 그대로 두었습니다(그래서 `ruff` 검사에서 뺐습니다). 남의 사이트·CDN 에 기대는 셋은 그쪽이 바뀌면 결과가 달라질 수 있습니다.
