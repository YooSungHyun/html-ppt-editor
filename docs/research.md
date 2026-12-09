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
| 글을 고칠 때는 스크립트가 바꾼 화면이 아니라 원본의 그 조각을 보여 준다 | 백오피스 `cardframe.js`(반면교사: [5] 는 살아 있는 DOM 을 통째 저장) | `src/html_ppt_editor/static/frame.js` `openText` |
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

## 시각 HTML 편집기 벤치마크 (2026-12-09)

만든 뒤 사용자가 "나모 웹에디터 같은 감성"과 GrapesJS·Interactive HTML Editor·Pinegrow·Froala 등의 벤치마킹을 요청했습니다. 열 가지 편집기를 같은 점검표(원본 보존, 화면 구성, 고르기, 서식 도구, 속성, 넣기, 표, 코드 보기, 기록, AI)로 보았고, 돌릴 수 있는 셋과 이 서비스는 같은 예시 파일로 직접 쟀습니다. 측정 스크립트와 결과는 `docs/bench/` 에 있습니다.

### 원본을 지키는가 — 고치지 않고 넣었다 빼기

| 편집기 | 어떻게 보았나 | 결과 |
|---|---|---|
| GrapesJS 0.23.9 (오픈소스 페이지 빌더) [B1] | 직접 띄워 설정 3가지 × 입력 2개 | 여섯 번 모두 바이트가 다름: 속성 순서 5곳, `<br>`→`<br/>`, `style` 속성이 id + CSS 규칙으로, CSS 를 다시 씀; 기본 설정은 `<script>`·`<head>` 를 지움 (`docs/bench/grapesjs/summary.txt`) |
| Froala 5.6.1 (상용 WYSIWYG) [B2] | CDN 으로 띄워 설정 3가지 | 문서의 Full Page 방식에서 13,224 B 72줄 → 7,724 B 1줄, `<script>`·`<style>`·data: 서체가 사라지고 `<b>`→`<strong>`; 가장 너그러운 설정도 Code View 를 켰다 끄면 63줄 → 134줄로 다시 씀 (`docs/bench/froala/summary.md`) |
| Interactive HTML Editor & Renderer [B4] | 그 사이트에서 13가지 경우 | UTF-8·CRLF 파일은 그대로, BOM 은 빠지고(13,227 → 13,224 B) EUC-KR 파일은 144 → 172 B 로 깨짐; 편집 화면에서 문서의 스크립트가 꺼짐 (`docs/bench/interactive/results.jsonl`) |
| Pinegrow 10.1 [B3], Dreamweaver [B5], TinyMCE [B6], CKEditor 5 [B7], Bootstrap Studio [B8], Webflow [B9] | 공식 문서(유료·데스크톱이라 실행하지 않음) | TinyMCE·CKEditor 는 스키마로 걸러 script·주석을 지운다고 문서에 적혀 있음; Pinegrow 는 10.1 부터 손대지 않은 코드를 그대로 둘 수 있으나 기본은 정렬을 켬 |
| 나모 웹에디터 5 [B10] | 강좌 1–12강 | 화면 구성의 기준(아래 표) — 원본 보존은 확인하지 못함 |
| **이 서비스** | 같은 경우를 실제 HTTP API 로 | UTF-8·CRLF·BOM·EUC-KR 모두 같은 바이트; 한 곳 고치기·굵게·지우기·옮기기·속성 넣고 빼기·HTML 탭 열고 적용·Enter 뒤 Backspace 모두 그 밖의 바이트 그대로 (`docs/bench/ours/result.json`) |

그래서 편집기 라이브러리를 들여오지 않고, 원본의 그 자리에만 쓰는 이 저장소의 엔진 위에 화면을 넓혔습니다. 어느 라이브러리를 붙여도 바이트 보존, 스크립트가 도는 카드 덱(차트·각주), CRLF·EUC-KR 중 하나 이상이 깨졌습니다.

### 기능 비교 — 분야의 표준과 이 서비스

같은 점검표로 본 편집기들이 무엇을 가졌는지와, 이 서비스가 그것을 어떻게 갖췄는지입니다. "가진 편집기"는 공식 문서·강좌로, GrapesJS·Froala·Interactive 는 직접 띄워서도 확인했습니다.

| 기능 | 가진 편집기 | 이 서비스 |
|---|---|---|
| 편집 / 코드 / 미리보기 보기 | 나모(탭), Dreamweaver(Design/Code/Live), Pinegrow, Froala, CKEditor, GrapesJS | 편집·HTML·미리보기 탭. HTML 탭은 바뀐 줄만 원본에 적용(Froala·Interactive 는 코드 보기를 켰다 끄기만 해도 문서 전체를 다시 씀) |
| 글 서식 도구 모음 | 나모, TinyMCE, CKEditor, Froala, Dreamweaver | 문단 형식·글꼴(문서가 가진 서체)·상대 크기·굵게·기울임·밑줄·취소선·글자색·배경색·링크·서식 지우기·정렬. 들여쓰기·목록 중첩은 대화로 |
| 고른 요소에 맞춰 바뀌는 속성 칸 | 나모 속성 대화상자, Dreamweaver Property Inspector, Froala 종류별 팝업, Pinegrow, Webflow, Bootstrap Studio | 종류별 속성(정렬·색·줄 간격·여백 / 그림 너비·높이·대체 글·링크 / 링크 주소 / 목록 종류 / 칸 세로 정렬), 오른쪽 클릭·그림 더블클릭으로 열림 |
| 부모 고르기·태그 경로 | Dreamweaver tag selector, Pinegrow, Interactive breadcrumb, GrapesJS | 경로 막대(`body › section.card › h2`) |
| 그림·표·목록·가로줄 넣기 | 공통(나모 삽입·표 메뉴) | 삽입 메뉴(고른 요소 뒤에) |
| 표 행·열 넣기·지우기 | 나모, TinyMCE, CKEditor, Froala, Dreamweaver, Interactive | 행·열 넣기·지우기. 칸 합치기·나누기는 하지 않음(합쳐진 표는 이유와 함께 거절, 대화로) |
| 기기 폭 미리보기 | Dreamweaver, Bootstrap Studio, GrapesJS, Interactive, Pinegrow | 전체·태블릿 768·휴대폰 390 |
| AI 에 고른 요소를 맥락으로 | TinyMCE, CKEditor, Bootstrap Studio, Pinegrow, GrapesJS Studio | 고른 요소가 요청에 실림("이거") |
| AI 가 고치는 방식 | Pinegrow(요소만 바꾸는 도구 — 다시 쓰기보다 빠르고 출력이 적다고 문서가 밝힘), GrapesJS Studio(컴포넌트 도구 호출, 고른 것은 모델이 다시 씀) | 정확히 한 곳의 글 → 새 글 도구(위 실측) |
| AI 변경 보여 주기 | CKEditor(변경별 적용·거절), Froala(적용 전 diff), Pinegrow(요소별 전후 창) | Claude 판마다 '바뀐 곳 보기'(전후 줄). 변경별 거절은 되돌리기로 |
| CSS 규칙·클래스 패널 | Webflow, Pinegrow, Dreamweaver | 없음 — 속성은 그 요소의 인라인 style 에만 씀 |
| 블록 끌어다 놓기 | GrapesJS, Bootstrap Studio, Webflow | 없음 — 새 페이지 만들기용 |

### 화면에 가져온 것과 이 저장소의 위치

| 가져온 것 | 어디서 | 이 저장소에서 |
|---|---|---|
| 편집 / HTML / 미리보기 탭, HTML 탭은 바뀐 줄만 원본에 적용(떠날 때도 적용) | 나모 [B10], Dreamweaver [B5], CKEditor [B7] (전체 다시 쓰기는 반면교사: Froala [B2], Interactive [B4]) | `src/html_ppt_editor/htmldoc.py` `apply_source`, `source_view`, `src/html_ppt_editor/static/app.js` `showTab` |
| 누르면 그 자리에서 쓰기, Enter 문단 나누기·Backspace 잇기, Shift+Enter 줄 나누기 | 나모 [B10] 1강 | `src/html_ppt_editor/static/frame.js` `openText`, `splitText`, `joinText`, `src/html_ppt_editor/htmldoc.py` `split_block`, `join_blocks` |
| 고정 서식 도구 모음(문단 형식·글꼴·크기·굵게·색·링크·서식 지우기·정렬) | 나모 [B10], TinyMCE [B6], CKEditor [B7], Froala [B2] | `src/html_ppt_editor/static/frame.js` `cmd`, `src/html_ppt_editor/htmldoc.py` `clean_fragment`, `patch_block`, `document_fonts` |
| 고른 요소의 종류별 속성(그림 크기·대체 글·링크, 목록 종류, 칸 세로 정렬…), 오른쪽 클릭 메뉴, 그림 더블클릭 | 나모 [B10] 2·3·8강, Dreamweaver Property Inspector [B5], Froala 팝업 [B2] | `src/html_ppt_editor/htmldoc.py` `set_props`, `set_style`, `src/html_ppt_editor/static/app.js` `openProps`, `showMenu` |
| 경로 막대로 부모 고르기 | Dreamweaver tag selector [B5], Pinegrow [B3], Interactive [B4] | `src/html_ppt_editor/static/app.js` `showPath` |
| 삽입 메뉴(표·목록·가로줄·새 문단·그림) | 나모 [B10] 7강, 공통 | `src/html_ppt_editor/htmldoc.py` `insert_after`, `snippet` |
| 표 행·열 넣고 지우기 | 나모 [B10] 7·8강, TinyMCE [B6], CKEditor [B7] | `src/html_ppt_editor/htmldoc.py` `table_op` |
| 기기 폭 미리보기 | Dreamweaver [B5], Bootstrap Studio [B8], GrapesJS [B1] | `src/html_ppt_editor/static/app.js` `setWidth` |
| AI 가 바꾼 곳 보기 | Pinegrow [B3], Froala [B2], CKEditor [B7] | `src/html_ppt_editor/htmldoc.py` `line_diff` |
| AI 는 요소 단위 도구로 고친다(다시 쓰기보다 빠르고 출력이 적다) | Pinegrow [B3], GrapesJS Studio [B1] — 위 실측과 같은 결론 | `src/html_ppt_editor/htmldoc.py` `apply_edits` |

### 보았지만 가져오지 않은 것

- 모델로 다시 직렬화(GrapesJS)하거나 화면의 DOM 을 원본으로 읽기(Froala, Interactive) — 위 측정대로 원본이 깨집니다.
- 편집 화면에서 문서의 스크립트 끄기(Froala, Interactive) — 카드 덱의 차트·각주가 사라집니다. 이 서비스는 격리된 틀 안에서 스크립트를 돌린 채 고칩니다.
- CSS 규칙·클래스 패널(Webflow, Pinegrow, Dreamweaver) — 개발자용이고 나모식 서식 단추와 다릅니다. 속성은 그 요소의 인라인 style 에만 씁니다.
- 끌어다 놓는 블록 라이브러리(GrapesJS, Bootstrap Studio, Webflow) — 새 페이지 만들기용입니다.
- 칸 합치기·나누기, 목록 들여쓰기, 여러 문단에 걸친 선택 — 원본 구조를 안전히 그 자리만 고치기 어렵습니다. Claude 에게 맡깁니다.
- 문서에 없는 글꼴 고르기 — 받은 파일에서 다르게 보입니다. 글꼴 상자는 문서가 가진 서체만 보입니다.
- 그림 크기 손잡이 끌기 — 배율이 걸린 카드에서 끈 크기가 화면과 어긋나, 속성의 숫자로 받습니다.

### 벤치마크 출처 (2026-12-09 열람)

- B1. GrapesJS — https://github.com/GrapesJS/grapesjs , https://app.grapesjs.com/docs-sdk/plugins/ai/overview
- B2. Froala — https://froala.com/wysiwyg-editor/docs/plugins/code-view-plugin/ , https://froala.com/wysiwyg-editor/examples/full-page/ , https://froala.com/wysiwyg-editor/docs/plugins/ai-assist-plugin/
- B3. Pinegrow — https://pinegrow.com/docs/ai-assistant/smart-html-editing-with-ai/ , https://pinegrow.com/docs/ai-assistant/review-ai-changes/ , https://pinegrow.com/release_notes/pinegrow-web-editor-10-1/
- B4. Interactive HTML Editor & Renderer — https://github.com/mncoleman/html-editor , https://html.mncoleman.com/
- B5. Dreamweaver — https://helpx.adobe.com/dreamweaver/using/set-text-properties-property-inspector.html , https://helpx.adobe.com/dreamweaver/using/presenting-content-tables.html
- B6. TinyMCE — https://www.tiny.cloud/docs/tinymce/latest/content-filtering/ , https://www.tiny.cloud/docs/tinymce/latest/available-toolbar-buttons/
- B7. CKEditor 5 — https://ckeditor.com/docs/ckeditor5/latest/features/source-editing/source-editing.html , https://ckeditor.com/docs/ckeditor5/latest/features/ai/ckeditor-ai-chat.html
- B8. Bootstrap Studio — https://bootstrapstudio.io/assistant , https://bootstrapstudio.io/docs/html.html
- B9. Webflow — https://developers.webflow.com/designer/reference/styles-overview
- B10. 나모 웹에디터 5 강좌 1–12강 — http://www.jinyhome.net/namo5_tutor/class_01.htm (https 인증서 오류로 http 로 열람)

## 확인하지 못한 것

- claude.ai 채팅의 artifacts 가 내부에서 고칠 때 통째로 다시 쓰는지 부분만 고치는지는 공개 문서에 없었습니다.
- v0 Design Mode, Lovable 의 요소 고르기가 모델에 정확히 무엇을 보내는지, GrapesJS AI 가 무엇으로 고치는지는 열어 본 글에 없었습니다.
- 사전 조사(아래 출처 1–10)의 도구들은 직접 돌려 보지 않고 코드와 문서를 읽었습니다(위 시각 편집기 벤치마크의 GrapesJS·Froala·Interactive 는 직접 띄워 쟀습니다). Morph 의 정확도·속도 수치는 업체의 주장입니다.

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
