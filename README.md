<p align="center">
  <img src="./assets/logo.png" alt="이음큐브" width="380" />
</p>

# eeumcube-cli (`eeum`)

[![CI](https://github.com/hjun1052/eeumcube-cli/actions/workflows/ci.yml/badge.svg)](https://github.com/hjun1052/eeumcube-cli/actions/workflows/ci.yml)
[![Python 3.9+](https://img.shields.io/badge/python-3.9%2B-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![Dependencies: Zero](https://img.shields.io/badge/dependencies-0%20(stdlib%20only)-2ea44f)](./pyproject.toml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](./LICENSE)

**로그인·API 키·외부 패키지 없이** Daum/Kakao **이음큐브 (`https://eeumcube.daum.net/moai?w=ai`)** 를 터미널 CLI · 로컬 OpenAI 호환 서버(**Chat + 무료 한국어 TTS**) · MCP 서버로 연결하는 Python 3.9+ 표준 라이브러리 프로젝트입니다.

> ⚠️ **비공식·개인 학습 목적 프로젝트**: 카카오/다음(Daum) 및 이음큐브와 무관합니다.

> **3사 통합 버전이 필요하신가요?** SKT 에이닷올 · 다음 이음큐브 · 카카오 톡톡박사를 하나의 OpenRouter급 API + 웹 대시보드로 묶은 **[ModooRouter (모두라우터)](https://github.com/hjun1052/modu-ai-cli)**도 함께 사용해 보세요!
>
> <a href="https://github.com/hjun1052/modu-ai-cli"><img src="https://raw.githubusercontent.com/hjun1052/modu-ai-cli/main/assets/banner.svg" alt="ModooRouter (모두라우터) — 한국 무료 AI 통합 API & CLI" width="680" /></a>

---

## 핵심 기능 (전부 무로그인 즉시 실행)

- **Zero Dependencies**: 외부 패키지 0개(Python 3.9+ stdlib only), macOS · Linux · Windows 지원
- **실시간 한국어 검색 & 딥리서치 CLI (`eeum`)**: `auto` / `speed` / `balanced` / `quality` 4단계 조사 모드, Aurora SSE 스트리밍, `-c` 멀티턴 이어가기, `-f` 파일 첨부, `429 upstream_at_capacity` 자동 백오프 재시도
- **무료 NC 바르코 한국어 TTS (`eeum tts`)**: 5개 한국어 화자(`mina`, `marceline`, `leila`, `lucas`, `mathias`), 긴 문장 자동 청킹, MP3 저장 및 `--play` 즉시 재생
- **실시간 트렌드 키워드 (`eeum trend`)**: 다음 실시간 트렌드 순위 조회 (`--json` 지원)
- **로컬 OpenAI 호환 서버 (`eeum serve`)**:
  - `POST /v1/chat/completions` (일반/스트리밍, `stream_options.include_usage`, 모델 `eeumcube` / `eeumcube-speed` / `eeumcube-balanced` / `eeumcube-quality`)
  - **`POST /v1/audio/speech`** — OpenAI TTS 스펙 호환 무료 한국어 MP3 생성 (`alloy`→`mina`, `nova`→`marceline`, `shimmer`→`leila`, `echo`→`lucas`, `onyx`→`mathias` 자동 매핑)
  - `GET /v1/trends` — 실시간 트렌드 JSON 엔드포인트
- **내장 stdio MCP 서버 (`eeum mcp`)**: `eeum_chat`, `eeum_trend`, `eeum_tts`, `eeum_list_threads` 4개 툴 + `eeum mcp install` 원클릭 등록

---

## 설치

**macOS / Linux:**
```bash
curl -fsSL https://raw.githubusercontent.com/hjun1052/eeumcube-cli/main/scripts/install.sh | bash
```

**Windows (PowerShell):**
```powershell
irm https://raw.githubusercontent.com/hjun1052/eeumcube-cli/main/scripts/install.ps1 | iex
```

**Python 패키지 (`pip` / `pipx` / `uv`):**
```bash
git clone https://github.com/hjun1052/eeumcube-cli.git
cd eeumcube-cli
pip install -e .
```

---

## 사용 예시

### 1. CLI 대화 · 딥리서치 · 트렌드 · 한국어 TTS
```bash
# 단발성 질문 / 깊은 조사(Deep Research)
eeum "오늘 서울 날씨 어때?"
eeum -m speed "코스피 마감 지수 한 줄 요약"
eeum -m quality "2026년 한국 AI 반도체 시장 정리해줘"
eeum -c "핵심 기업 3곳만 표로 정리해줘"

# 실시간 트렌드 키워드 (무로그인)
eeum trend
eeum trend --json

# 무료 NC 바르코 한국어 TTS (무로그인 MP3)
eeum tts --list-voices
eeum tts "안녕하세요, 이음큐브입니다." -o hello.mp3 --play
eeum tts "차분한 남성 목소리입니다." --voice lucas --speed 1.05 -o lucas.mp3

# 대화형 REPL (/mode, /trend, /tts, /threads, /new)
eeum
```

### 2. Python `openai` SDK 연동 (Chat + 무료 한국어 TTS!)
```bash
eeum serve --port 8788
```
```python
from openai import OpenAI

client = OpenAI(base_url="http://127.0.0.1:8788/v1", api_key="not-needed")

# Chat Completions
resp = client.chat.completions.create(
    model="eeumcube-speed",
    messages=[{"role": "user", "content": "오늘 서울 날씨 한 줄로 알려줘"}],
)
print(resp.choices[0].message.content)

# OpenAI 호환 무료 한국어 TTS (/v1/audio/speech)
with client.audio.speech.with_streaming_response.create(
    model="tts-1",
    voice="mina",  # mina, marceline, leila, lucas, mathias (또는 alloy/nova/echo/onyx/shimmer)
    input="안녕하세요. 이음큐브 무료 한국어 음성 합성입니다.",
) as audio:
    audio.stream_to_file("output.mp3")
```

### 3. MCP 원클릭 등록 (Claude Desktop / Cursor / Claude Code / Antigravity)
```bash
eeum mcp install       # 설치된 AI 클라이언트 자동 감지 & 등록
eeum mcp status        # 등록 상태 확인
eeum mcp uninstall     # 등록 해제
```

---

## 면책 조항 (Disclaimer)

본 프로젝트는 비공식·개인 학습 및 연구 목적의 오픈소스 도구이며 카카오/다음(Daum) 및 이음큐브와 어떠한 제휴·승인 관계도 없습니다. 서비스 정책 변경에 따라 사전 예고 없이 동작이 중단될 수 있습니다.
