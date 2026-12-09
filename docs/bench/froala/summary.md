# Froala 5.6.1 왕복 측정 — 고치지 않고 넣었다 뺐을 때 (2026-12-09)

다시 돌리기: `uv run python docs/bench/froala/roundtrip.py`
(jsDelivr 의 froala-editor@5.6.1 pkgd + 문서가 Code View 에 요구하는 CodeMirror 5.3.0, headless Chromium, playwright 1.62.0)
입력: `tests/fixtures/cardnews.html`(13,224 바이트, 72줄), `variant-input.html`(위 + HTML 주석 2개, `<my-badge>`, 속성 순서가 특이한 `<a>`)
절차: `new FroalaEditor('#ed', opts, cb)` → cb 안에서 `editor.html.set(src)` → 1.5초 → `editor.html.get()`, `html.get(true)` → Code View 켜기 `codeView.get()` → 끄기 → `html.get()`.
설정: `default`={}, `fullpage`={fullPage:true}(문서의 Full Page 예제 그대로), `fullpage-permissive`={fullPage, htmlUntouched, htmlRemoveTags:[], htmlAllowedTags:['.*'], htmlAllowedAttrs:['.*'], htmlAllowComments}.

| 항목 | 원본 | default | fullpage(문서 방식) | fullpage-permissive |
|---|---|---|---|---|
| 바이트 / 줄 | 13,224 / 72 | 7,567 / **1** | 7,724 / **1** | 13,264 / 63 |
| 바이트 같음 | - | 아니오 | 아니오 | 아니오 |
| doctype·`<html lang>`·`<head>` | 있음 | **모두 없어짐**, `<title>` 이 본문 첫 `<p>12호 &mdash; …</p>` 로 | 있음(`<!DOCTYPE html>` 대문자), head 안 줄바꿈 없어짐 | 있음, head 가 한 줄로 |
| `<script>` | 1 | **0** | **0** | 1, 본문 바이트 같음 |
| `<style>` | 1 | **0** | **0** | 1, 본문 바이트 같음 |
| data: (서체·로고) | 2 | 1 (서체 사라짐) | 1 (서체 사라짐) | 2, 같음 |
| HTML 주석(variant) | 2 | - | 2 남음 | 2 남음 |
| 모르는 태그 `<my-badge>`(variant) | 1 | - | **0 (사라짐)** | 1 남음 |
| 속성 순서 | - | 바뀐 것 0 | 바뀐 것 0 | 바뀐 것 0 |
| 속성 값 | - | `<img>` 2개에 `fr-fic fr-dii` 클래스, `style="color:#F37321"`→`…;` | 같음 | `style` 끝에 `;` 만 |
| 태그 바꿔치기 | - | `<b>`×4→`<strong>`, `<i>`→`<em>` | 같음 | **같음(설정으로 못 막음)** |
| 글자 → 엔티티 | - | `·`→`&middot;`, `—`→`&mdash;` | `·`→`&middot;` | `·`→`&middot;` |
| 빈 요소 | `<div id="trend"></div>` | `<br>` 들어감 | `<br>` 들어감 | 그대로 |
| `[^1]` 표시 | 1 | 1 | 1 | 1 |
| 편집 화면에서 문서 스크립트 실행 | - | 안 됨 | 안 됨 (`#trend` 막대 0, `li sup` 0) | 안 됨 (스크립트 요소는 있으나 막대 0, sup 0) |
| Code View 켰다 끈 뒤 `html.get()` | - | 같음 | 같음 | **바뀜: 63→134줄, CSS·스크립트가 탭 들여쓰기로 다시 써짐** |
| `codeView.get()` | - | 54줄로 정렬 | 63줄로 정렬 | 143줄로 정렬(CSS 규칙마다 쪼갬) |
| `html.get(true)` = `html.get()` | - | 예 | 예 | 예 |
| 편집기 흔적 | - | `fr-` 4곳 | `fr-` 4곳 | 0 |

글만 놓고 보면(공백 무시) fullpage·permissive 모두 원본과 같다. default 는 `<title>` 글이 본문으로 들어와 다르다.

화면: `screenshot-fullpage-toolbar.png`(문서 방식: `<style>` 이 지워져 카드 꼴 없이 맨 글), `screenshot-permissive.png`(카드 격자는 나오나 막대그래프 빈 칸, 카드 흰 배경이 흰 바탕에 묻힘, `.kicker b` 의 주황 "01" 이 회색 — `<b>`→`<strong>` 때문으로 보임), `screenshot-image-popup.png`(그림을 누르면 모서리 손잡이 + 팝업 12단추).
파일: `out-<설정>--<입력>.html`(html.get), `…-codeview.html`, `…-after-codeview.html`, `diff-<설정>--<입력>.txt`(base64 를 접은 unified diff), `results.json`(모든 수치·툴바 단추·콘솔), `commands.json`(`commands.py`: 등록된 명령 195개·플러그인 48개·표 메뉴).
