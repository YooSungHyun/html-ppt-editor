# 서버로 열기

혼자 쓸 때는 [빠른 시작](../README.md#빠른-시작)만으로 충분합니다. 이 문서는 다른 기계에서 띄우거나 여럿이 쓸 때를 다룹니다.

## 실행 옵션

```bash
uv run html-ppt-editor --port 9000 --data ./data --budget 3
```

| 옵션 | 기본값 | 설명 |
|---|---|---|
| `--port` | `8000` | 포트 |
| `--host` | `127.0.0.1` | 묶을 주소. 기본값이면 이 컴퓨터에서만 열립니다. |
| `--data` | `./data` | 문서·버전·대화를 두는 폴더 |
| `--budget` | `3` | 요청 하나에 쓸 Claude 비용 상한(달러) |
| `--allow-host` | 없음 | 서버를 열 때 쓸 이름을 더합니다. 여러 번 줄 수 있습니다. |
| `--ask-key` | 꺼짐 | 서버에 `ANTHROPIC_API_KEY`가 있어도 쓰지 않고, 사용자가 화면에 넣은 API 키로 Claude를 부릅니다. |
| `--terminal` | 꺼짐 | 대화 칸 대신 Claude Code를 터미널 그대로 띄웁니다. [아래](#claude-code-터미널로-쓰기)를 보세요. |

> [!WARNING]
> `ANTHROPIC_API_KEY`를 설정한 서버를 `--ask-key` 없이 `--host 0.0.0.0`으로 열면, 그 주소에 닿는 누구나 그 키로 요청을 보낼 수 있습니다.

## API 키

대화 칸은 Claude를 Anthropic API 키로만 부릅니다. 키는 [Claude Console](https://platform.claude.com/settings/keys)에서 만듭니다.

- 서버에 `ANTHROPIC_API_KEY`가 있으면 그 키를 씁니다.
- 없거나 `--ask-key`를 주면 편집 화면에 **API 키** 칸이 나오고, 각자 넣은 키를 씁니다.

Claude 구독(Pro·Max 등) 로그인이나 `claude setup-token`으로 만든 토큰은 쓰지 않고, 화면에 넣어도 받지 않습니다. Anthropic은 다른 서비스가 구독 로그인 정보를 모으거나 대신 쓰는 것을 허용하지 않습니다([Claude Code 법적 안내](https://code.claude.com/docs/en/legal-and-compliance)).

## Claude Code 터미널로 쓰기

본인의 Claude 구독으로 쓰는 방법입니다. 대화 칸 자리에 Anthropic이 배포한 Claude Code가 수정 없이 그대로 뜨고, 거기에 본인 계정으로 로그인합니다. Docker가 필요하고 Linux와 macOS에서만 됩니다.

```bash
docker build -t hpe-claude docker/claude
uv run html-ppt-editor --terminal
```

1. 문서를 열면 오른쪽에 터미널이 뜹니다. 처음 한 번 로그인 방식을 고르고, 나온 주소에서 로그인한 뒤 받은 코드를 붙여 넣습니다.
2. 터미널에 고칠 내용을 적습니다. 미리보기에서 요소를 골라 두면 "이거"로 가리킬 수 있습니다.

- 문서 도구 다섯 개, 되돌리기, 고친 기록은 대화 칸과 같습니다. `--budget`은 적용되지 않고 본인 구독의 사용량을 씁니다.
- Claude Code는 네트워크가 없는 컨테이너에서 돕니다. Anthropic 주소로만 나갈 수 있고, 이 기계의 파일과 다른 서비스에는 닿지 않습니다.
- 로그인 정보와 대화 기록은 Docker 볼륨 `hpe-room-me`에 남습니다. 이 기계의 관리자는 볼 수 있습니다. 터미널에서 `/logout`을 치면 로그인 정보가 지워집니다.
- Claude Code는 문서마다 하나씩 뜨고, 화면을 닫은 뒤 30분이 지나면 꺼집니다. 다시 열면 대화가 이어집니다.

> [!IMPORTANT]
> 한 사람용입니다. 사람을 가리는 기능이 없어 여럿이 열면 한 사람의 로그인을 함께 쓰게 되므로, `127.0.0.1` 밖으로는 열리지 않게 막아 두었습니다. 다른 사람에게 Claude Code를 띄워 주는 서비스에는 Anthropic의 조건이 따릅니다([Claude Code 법적 안내](https://code.claude.com/docs/en/legal-and-compliance)).

## 받는 주소

서버는 `localhost`, `127.0.0.1`, `::1`과 `--host`로 준 주소로 들어온 요청만 받습니다. 사내 DNS 이름처럼 다른 이름으로 열려면 `--allow-host`로 더하세요. 다른 웹 페이지가 자기 도메인을 127.0.0.1로 돌려 이 서버를 부르는 공격(DNS rebinding)을 막기 위한 제한입니다.

## 원격 기계에서 혼자 쓰기

VM에서 띄웠다면 SSH 터널로 여는 편이 가장 안전합니다.

```bash
ssh -L 9000:127.0.0.1:8000 <원격 기계>
```

그다음 내 브라우저에서 http://localhost:9000 을 엽니다.

## 여럿이 쓰는 서버

```bash
uv run html-ppt-editor --ask-key \
  --host <프록시만 닿는 주소> --port 8401 \
  --data ./data/shared --allow-host <바깥 도메인>
```

### 1. 비밀번호를 거는 프록시 뒤에 둡니다

이 서버에는 계정이 없습니다. 주소에 닿는 사람은 모두 같은 문서 목록을 보고 고칠 수 있습니다. 리버스 프록시에서 비밀번호를 걸고, 서버는 그 프록시만 닿는 주소에 묶으세요. Caddy라면 이렇게 씁니다.

```caddyfile
editor.example.com {
    basic_auth {
        <사용자 이름> <caddy hash-password 로 만든 해시>
    }
    reverse_proxy <프록시만 닿는 주소>:8401
}
```

프록시가 `X-Frame-Options: DENY`를 붙인다면 이 사이트에서는 `SAMEORIGIN`으로 바꿔야 미리보기가 보입니다.

### 2. 각자 API 키를 넣습니다

자기 API 키를 편집 화면의 **API 키** 칸에 넣습니다. 비용은 각자의 계정에 청구됩니다.

- 키는 그 사람의 브라우저(localStorage)에만 저장됩니다.
- 서버는 요청이 도는 동안 claude 프로세스에만 키를 건네고, 파일이나 대화 기록에 남기지 않습니다.
- 키가 서버를 거쳐 가므로 반드시 HTTPS로 여세요. 서버를 운영하는 사람을 믿을 수 있을 때만 넣으세요.
- 칸이 비어 있으면 Claude 요청만 꺼집니다. 목록, 올리기, 손으로 고치기, 내려받기는 그대로 됩니다.
- claude 프로세스는 이 기계의 `~/.claude`가 아니라 `<data>/claude-config`를 씁니다. 그래서 서버 주인의 Claude 로그인이 대신 쓰이지 않습니다.

### 같은 문서를 함께 열면

- 한 사람이 고친 것이 다른 사람의 화면에도 바로 나타납니다.
- 같은 요소를 거의 동시에 고치면 늦은 쪽은 "문서가 바뀌었습니다"라는 안내를 받고 다시 해야 합니다.
- Claude 요청은 문서마다 한 번에 하나만 돕니다.
- 되돌리기는 사람이 아니라 문서 단위입니다.
- 보고 있던 장도 문서 단위로 기억하므로, 화면이 다시 그려질 때 다른 사람이 보던 장으로 옮겨질 수 있습니다.
