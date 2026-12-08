# 대화로 HTML 을 고치는 도구는 어떻게 만드나 — 조사와 이 프로젝트의 선택

이 문서는 html-ppt-editor 를 만들기 전에 비슷한 도구들이 실제로 어떻게 만들어졌는지 찾아본 기록입니다. 출처는 모두 2026-12-08 에 직접 열어 본 것이고, 코드 저장소는 그날의 `main` 을 읽었습니다.

## 질문

이미 있는 HTML 페이지나 HTML 슬라이드를 LLM 과 대화하며(또는 미리보기를 눌러) 고치는 도구들은
① 모델이 문서를 어떻게 바꾸게 하는가, ② 미리보기를 어떻게 격리하고 화면에서 고른 요소를 원본의 어디로 잇는가,
③ 판·되돌리기·답 스트리밍·내보내기를 어떻게 하는가, ④ 인라인 그림·서체가 박힌 큰 문서를 어떻게 다루는가.

## 답

기존 파일을 고치는 도구는 대부분 **모델이 도구 호출로 "정확히 한 곳에만 있는 글 → 새 글"을 주고, 0곳·여러 곳이면 오류를 돌려받아 다시 하게** 합니다(Anthropic text editor tool, 그 계열의 에이전트 편집기). 통째로 다시 쓰게 하는 쪽(Bolt)은 느리고 비싸며, 자유 글 SEARCH/REPLACE 블록을 파싱하는 쪽(DeepSite, anycoder)은 고유성을 보지 않고 실패를 모델에게 알리지 않습니다. 미리보기는 출처가 다른 sandbox 에서 그리고(Claude artifacts), 클릭은 렌더된 사본에만 원본 위치를 찍어 원본에 잇는 것이 주류입니다(open-slide, Lovable). 되돌리기는 모델 도구가 아니라 앱이 맡고(text editor tool 이 `undo_edit` 를 뺐습니다), 답은 스트리밍하며 멈출 수 있게 합니다. 큰 data: 덩어리를 자리표로 접었다가 되살리는 방식을 HTML 편집기에 쓴 공개 사례는 찾지 못했습니다 — 그래서 자리표가 하나도 바뀌지 않았는지 검사하는 일을 함께 넣었습니다.

이것은 백오피스의 카드뉴스 고치기가 이미 하던 방식(원본이 정본, 화면의 조각만 패치, sandbox 틀, 도구로 정확히 치환, 판·되돌리기, 요청에 화면 상태 싣기)과 같은 방향이어서, 그 뼈대를 일반 HTML 용으로 옮겼습니다.

## 가져온 것과 이 저장소의 위치

| 가져온 것 | 어디서 | 이 저장소에서 |
|---|---|---|
| 정확히 한 곳의 old → new, 0곳·여러 곳이면 몇 곳인지와 함께 오류로 돌려 다시 하게 | [1] text editor tool, 백오피스 `card_edit` | `src/html_ppt_editor/htmldoc.py` `apply_edits` |
| 한 호출의 여러 수정은 통째로 적용하거나 통째로 거절, Claude 의 한 요청 = 되돌리기 한 번 | [10] 오래된 사본 거절, 백오피스 `commit` | `src/html_ppt_editor/store.py` `commit`, `_back` |
| 되돌리기·판은 앱이 맡는다(판마다 파일) | [1] `undo_edit` 제거·백업 권고, [7] commit 판 목록 | `src/html_ppt_editor/store.py` `move` |
| 미리보기 사본에만 원본 위치 표시를 찍고, 저장·다운로드는 원본에서 | [6] `data-slide-loc`, [3] stable ID | `src/html_ppt_editor/htmldoc.py` `stamp`, `patch_fragment` |
| 글을 고칠 때는 스크립트가 바꾼 화면이 아니라 원본의 그 조각을 보여 준다 | 백오피스 `cardframe.js`(반면교사: [5] 는 살아 있는 DOM 을 통째 저장) | `src/html_ppt_editor/static/frame.js` `start` |
| 고른 요소는 크기에 상한을 두고 data: 를 가려 대화에 싣는다 | [4] `ElementEvidence`·`minimizeUrlAttribute` | `src/html_ppt_editor/htmldoc.py` `describe_element` |
| 지난 요청 뒤 사람이 손으로 고친 것·되돌린 것을 다음 요청에 싣는다 | [9] `<modifications>`, 백오피스 `request_text` | `src/html_ppt_editor/agent.py` `request_text` |
| 미리보기는 `allow-same-origin` 없는 sandbox + CSP, 서버는 상태를 바꾸는 요청에 Origin 검사 | [10] sandboxed origin·CSP (반면교사: [5] 의 `allow-same-origin`) | `src/html_ppt_editor/preview.py` `FRAME_CSP`, `src/html_ppt_editor/web.py` `_same_origin` |
| 틀이 보낸 메시지는 그 틀의 창에서 온 정해진 종류만 받는다 | [5] 의 약점을 피함 | `src/html_ppt_editor/static/app.js` (message 처리) |
| 답과 도구 진행을 흘려보내고(SSE) 멈추기를 둔다 | [5] SSE, [7] stream + AbortController | `src/html_ppt_editor/web.py` `events`, `src/html_ppt_editor/agent.py` `stop` |
| 큰 data: 덩어리는 짧은 자리표로 접어 보내고, 되살릴 때 모든 자리표가 그대로인지 검사(지우기·복제만 허용) | [10] data URI 가 토큰 비용의 주범, [4] redaction, Discourse(자리표 되풀이 위험) | `src/html_ppt_editor/htmldoc.py` `fold`, `unfold` |
| 큰 문서는 개요 + 줄 범위 읽기 + 찾기로, 한 번 읽기에 상한 | [1] `view_range`·`max_characters`, 백오피스 `card_read` | `src/html_ppt_editor/htmldoc.py` `outline`, `read_lines`, `search` |

## 보았지만 쓰지 않은 것

- 통째로 다시 쓰기([9], Aider `whole` [2]) — 아래 실측대로 큰 문서에서 느리고 비쌉니다.
- 자유 글 SEARCH/REPLACE 파싱([7], [8]) — 첫 일치만 바꾸거나 모두 바꾸고, 실패를 모델이 모릅니다.
- 미리보기의 살아 있는 DOM 을 통째 저장([5]) — 스크립트가 바꾼 화면이 원본에 섞입니다.
- 편집마다 `claude -p` 를 권한 우회로 띄워 파일을 직접 고치게 하기([5]) — 범위 통제와 원자성이 약합니다. 대신 Agent SDK 안의 문서 도구 다섯 개만 줍니다.
- 원본에 주석 표지를 넣었다가 일괄 적용([6]) — 사용자 파일을 더럽힙니다.
- 영역 끌기 + 주석 단 스크린샷([5], [3]) — 서버 쪽 렌더가 필요하고 요청 밖입니다.
- AST·React 컴포넌트 매핑([3], [4]) — React 프로젝트용이라 아무 HTML 에 맞지 않습니다.
- 병합 전용 모델(Morph Fast Apply) — 별도 서비스·키가 필요하고 바이트 보존을 보장하지 않습니다.

## 실측: 도구로 치환 vs 통째로 다시 쓰기

같은 요청을 두 방식으로 보냈습니다(claude-agent-sdk 0.2.190, claude-sonnet-5-5, 두 방식 모두 data: 덩어리와 긴 style/script 본문을 접어서 보냄).

| 입력 | 방식 | 시간 | 비용 | 출력 토큰 | 요청 밖 변화 |
|---|---|---|---|---|---|
| 일반 6장 덱 2.5K자 | 도구 치환 | 5.5초 | $0.016 | 296 | 없음 |
| 일반 6장 덱 2.5K자 | 다시 쓰기 | 9.1초 | $0.023 | 1,460 | 없음* |
| 실제 카드뉴스 덱 333K자 (1차) | 도구 치환 | 6.0초 | $0.047 | 372 | — |
| 실제 카드뉴스 덱 333K자 (1차) | 다시 쓰기 | 49.4초 | $0.138 | 9,609 | — |
| 실제 카드뉴스 덱 333K자 (2차) | 도구 치환 | 6.2초 | $0.008 | 389 | 없음 |
| 실제 카드뉴스 덱 333K자 (2차) | 다시 쓰기 | 49.3초 | $0.098 | 9,584 | 없음* |

\* 다시 쓰기 결과에서 문서 끝 줄바꿈이 빠졌지만, 이것은 시험용 코드가 답을 꺼내는 정규식 탓이었습니다(모델의 답에는 있었습니다). 그래서 "요청 밖 변화"로는 두 방식이 갈리지 않았습니다. 1차 덱 실행은 시험용 코드의 되살리기 버그로 결과 파일이 망가져 변화는 재지 않았지만, 시간·비용은 유효한 측정입니다.

결론: 큰 덱에서 도구 치환이 두 번 모두 약 8배 빠르고, 출력 토큰은 약 25배 적고, 비용은 3–12배 쌌습니다. 다시 쓰기의 시간과 출력은 문서 크기에 비례해 늘고, 접지 않은 큰 문서에서는 출력 한도에 걸립니다. 그래서 도구 치환을 골랐습니다.

이 서비스의 실제 도구(개요·줄 읽기·찾기로 나눠 읽음)로 잰 값은 `scripts/smoke_claude.py` 가 남깁니다 — 지어낸 카드 덱에서 네 요청이 각각 2–5초, 합계 약 $0.035 였습니다.

## 확인하지 못한 것

- claude.ai 채팅의 artifacts 가 내부에서 고칠 때 통째로 다시 쓰는지 부분만 고치는지는 공개 문서에 없었습니다.
- v0 Design Mode, Lovable 의 요소 고르기가 모델에 정확히 무엇을 보내는지, GrapesJS AI 가 무엇으로 고치는지는 열어 본 글에 없었습니다.
- 위 도구들을 직접 돌려 보지는 않았고, 코드와 문서를 읽었습니다. Morph 의 정확도·속도 수치는 업체의 주장입니다.

## 출처 (모두 2026-12-08 열람)

1. Anthropic, Text editor tool — https://platform.claude.com/docs/en/agents-and-tools/tool-use/text-editor-tool
2. Aider, Edit formats — https://aider.chat/docs/more/edit-formats.html
3. Lovable, How we built the Visual Edits feature — https://lovable.dev/blog/visual-edits , 현재 문서 https://docs.lovable.dev/features/preview-toolbar
4. Onlook — https://github.com/onlook-dev/onlook/blob/main/GLOSSARY.md , https://github.com/onlook-dev/onlook/blob/main/packages/events/src/elements.ts , https://github.com/onlook-dev/onlook/blob/main/apps/studio/src/preload/guest-evidence.ts , https://docs.onlook.com/developers/architecture
5. slides-grab — https://github.com/NomaDamas/slides-grab (src/editor/codex-edit.js, src/editor/js/editor-direct-edit.js, src/editor/editor.html)
6. open-slide — https://github.com/open-slide/open-slide , https://github.com/open-slide/open-slide/blob/main/packages/core/skills/apply-comments/SKILL.md
7. DeepSite — https://huggingface.co/spaces/enzostvs/deepsite/blob/main/lib/prompts.ts (lib/format.ts, app/api/ask/route.ts)
8. anycoder — https://huggingface.co/spaces/akhaliq/anycoder/blob/main/backend_search_replace.py
9. Bolt.new — https://github.com/stackblitz/bolt.new/blob/main/app/lib/.server/llm/prompts.ts
10. Claude Code, Share session output as artifacts — https://code.claude.com/docs/en/artifacts ; Simon Willison, How Anthropic built Artifacts — https://www.simonwillison.net/2024/Aug/28/how-anthropic-built-artifacts
- 그 밖에: Morph Fast Apply https://docs.morphllm.com/quickstart , Discourse "Managing images in AI context" https://meta.discourse.org/t/managing-images-in-ai-context/380828
