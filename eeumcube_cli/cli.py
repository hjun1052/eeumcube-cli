"""CLI entrypoint for eeumcube-cli (이음큐브 https://eeumcube.daum.net)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import List, Optional

from . import __version__
from .client import (
    BASE_URL,
    OPTIMIZATION_MODES,
    TTS_VOICES,
    EeumAPIError,
    EeumClient,
    extract_cookie_from_curl,
)
from .mcp_server import EeumMCPServer, install_mcp_clients, mcp_clients_status, uninstall_mcp_clients
from .server import DEFAULT_HOST, DEFAULT_PORT, run_server

SUBCOMMANDS = {"chat", "trend", "tts", "threads", "ls", "history", "rename", "delete", "rm", "auth", "serve", "mcp"}


def _c(text: str, code: str, stream: Any = None) -> str:
    st = stream or sys.stdout
    if os.environ.get("NO_COLOR") or not hasattr(st, "isatty") or not st.isatty():
        return text
    return f"\033[{code}m{text}\033[0m"


def _play_audio(path: Path) -> None:
    if sys.platform == "darwin" and shutil.which("afplay"):
        subprocess.run(["afplay", str(path)], check=False)
    elif shutil.which("ffplay"):
        subprocess.run(["ffplay", "-nodisp", "-autoexit", "-loglevel", "quiet", str(path)], check=False)
    elif shutil.which("mpg123"):
        subprocess.run(["mpg123", "-q", str(path)], check=False)


def _run_turn(
    client: EeumClient,
    prompt: str,
    thread_id: Optional[str] = None,
    mode: str = "auto",
    attach_files: Optional[List[Path]] = None,
    as_json: bool = False,
    show_progress: bool = True,
) -> int:
    file_ids: List[str] = []
    for fp in attach_files or []:
        if show_progress and not as_json:
            print(_c(f"⋯ 파일 업로드 중: {fp.name}", "2", sys.stderr), file=sys.stderr, flush=True)
        up = client.upload_file(fp)
        file_ids.append(up["file_id"])

    streamed = False

    def on_status(msg: str) -> None:
        if show_progress and not as_json and not streamed:
            print(_c(f"⋯ {msg}", "2", sys.stderr), file=sys.stderr, flush=True)

    def on_delta(chunk: str) -> None:
        nonlocal streamed
        if as_json:
            return
        streamed = True
        sys.stdout.write(chunk)
        sys.stdout.flush()

    res = client.chat(
        text=prompt,
        thread_id=thread_id,
        optimization_mode=mode,
        file_ids=file_ids or None,
        on_delta=on_delta,
        on_status=on_status,
    )

    if as_json:
        print(
            json.dumps(
                {
                    "thread_id": res.thread_id,
                    "item_id": res.item_id,
                    "text": res.text,
                    "sources": res.sources,
                    "status": res.status,
                    "error": res.error,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 1 if res.error else 0

    if not streamed and res.text:
        sys.stdout.write(res.text)
    if streamed or res.text:
        if not (res.text or "").endswith("\n"):
            sys.stdout.write("\n")
        sys.stdout.flush()
    if res.sources:
        print(_c("\n[참고 출처]", "1;36", sys.stdout))
        for idx, s in enumerate(res.sources[:6], 1):
            print(f"  {idx}. {s['title']} ({s['url']})")
    if res.error:
        print(_c(f"안내: {res.error}", "33", sys.stderr), file=sys.stderr)
        return 1
    return 0


_JELLY_RGB = (
    ("", "", "", "", "", "", "", "fc2d47", "fd1d3a", "fd1c39", "fc1d3a", "fc2541", "", "", "", "", "", ""),
    ("", "", "", "", "", "fb5a6a", "fb465a", "fc324a", "fd203d", "fd1d3b", "fc1f3c", "fc2a45", "fc384d", "", "", "", "", ""),
    ("", "", "", "", "fa5665", "f94e5e", "f93d50", "f92a41", "fb1c38", "fc1d3b", "fc203b", "fb313c", "fc433f", "fc4d3f", "", "", "", ""),
    ("", "", "", "f73749", "f93a48", "fa3543", "f82a3b", "f71c31", "f81831", "fb1c38", "fb2a33", "fb3d2a", "fb4e26", "fc5923", "fb601e", "", "", ""),
    ("", "", "f21d38", "f61d31", "fa1c29", "fc1723", "f91323", "f71327", "f6162d", "f92433", "fb362b", "fb4a1e", "fc5b13", "fc6710", "fc700e", "fc740e", "", ""),
    ("", "e62953", "ee1d3b", "f4152b", "f90f1e", "fb0c1a", "f81021", "f61327", "", "", "fa4027", "fb5319", "fb6411", "fa750e", "f5860f", "f18c11", "ed8717", ""),
    ("", "df356d", "e9254e", "ef1b38", "f3162f", "f51429", "", "", "", "", "", "", "f56d17", "e08924", "d29c2c", "caa331", "ca9c35", ""),
    ("d04b9c", "d64591", "df3878", "e62b5c", "ea234a", "e92247", "e32a53", "", "", "", "", "df6843", "d58236", "c19a3f", "b5a947", "b4af47", "b4ac48", "b3a74b"),
    ("be59bb", "c159c0", "c656bb", "cc4da8", "d1448f", "cd4181", "be4b8d", "aa5ca6", "", "", "b46994", "c47467", "b89056", "a2a95d", "a0b55f", "a3bb5c", "a6b95a", "a5b25c"),
    ("ac68da", "ac69de", "ae68de", "b066d8", "a568d0", "946dcb", "8474cd", "767cd5", "6c82dd", "6c83df", "7980d2", "8b8fa1", "86a68a", "7bb689", "7abd88", "7dc285", "80c182", "81bb83"),
    ("a470ea", "a571ec", "a571ec", "9774eb", "827ae8", "6f80e5", "5e88e8", "538dec", "4e8ff0", "4f90f0", "5495e6", "5da5c8", "62b4ae", "5cbea9", "57c1ab", "56c2ab", "59c1a8", "5fbfa5"),
    ("a375f2", "a576f5", "9e78f5", "867df1", "6d84f0", "578cf1", "4b90f3", "4392f5", "3f93f7", "4195f4", "48a0e2", "4eaecc", "51bbb9", "4ac0b9", "43c1bc", "41c2bd", "45c2bb", "4cc0b6"),
    ("a278f8", "a57afb", "977dfa", "7a83f5", "5f8af4", "4c90f5", "4093f7", "3695fa", "3196fb", "3799f4", "42a6de", "4ab3c9", "49bdbe", "3fc0c2", "34c2c8", "2ec3cc", "36c2c7", "40c0c0"),
    ("", "9f7afa", "8e7ef8", "7285f6", "5a8cf5", "", "", "3096fb", "2a97fd", "329af6", "3fa6e0", "", "", "3cbfc6", "32c2cb", "2cc3ce", "32c2cb", ""),
)


def _hex_rgb(h: str) -> tuple:
    return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)


def render_jelly_logo(use_color: bool = True) -> List[str]:
    """Render the EumCube rainbow jellyfish emblem as 7 rows of TrueColor Unicode half-blocks."""
    lines: List[str] = []
    for y in range(0, len(_JELLY_RGB), 2):
        top_row = _JELLY_RGB[y]
        bot_row = _JELLY_RGB[y + 1]
        parts: List[str] = []
        for t, b in zip(top_row, bot_row):
            if not t and not b:
                parts.append(" ")
            elif not use_color:
                parts.append("█" if (t and b) else ("▀" if t else "▄"))
            elif t and b:
                tr, tg, tb = _hex_rgb(t)
                br, bg, bb = _hex_rgb(b)
                parts.append(f"\033[38;2;{tr};{tg};{tb};48;2;{br};{bg};{bb}m▀\033[0m")
            elif t:
                tr, tg, tb = _hex_rgb(t)
                parts.append(f"\033[38;2;{tr};{tg};{tb}m▀\033[0m")
            else:
                br, bg, bb = _hex_rgb(b)
                parts.append(f"\033[38;2;{br};{bg};{bb}m▄\033[0m")
        lines.append("".join(parts))
    return lines


def _run_repl(client: EeumClient, thread_id: Optional[str] = None, mode: str = "auto") -> int:
    use_color = not os.environ.get("NO_COLOR") and hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
    logo_lines = render_jelly_logo(use_color=use_color)
    info = {
        2: f"  {_c('이음큐브 CLI', '1;36', sys.stdout)} {_c(f'v{__version__}', '2', sys.stdout)}",
        3: f"  {_c(f'모드: {mode} ({OPTIMIZATION_MODES.get(mode, mode)})', '2', sys.stdout)}",
        4: f"  {_c('/help 명령어 · /trend 트렌드 · /tts 음성 · /exit 종료', '2', sys.stdout)}",
    }
    print()
    for idx, ln in enumerate(logo_lines):
        print(f"  {ln}{info.get(idx, '')}")
    print()
    cur_tid = thread_id
    cur_mode = mode
    while True:
        try:
            line = input(_c("eeum> ", "1;34", sys.stdout)).strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in ("/exit", "/quit", "/q"):
            return 0
        if line == "/help":
            print("  /new                  새 대화 시작")
            print("  /mode <auto|speed|balanced|quality>  조사 모드 변경")
            print("  /trend                실시간 트렌드 키워드 보기")
            print("  /tts <문장>           NC 바르코 TTS로 바로 읽어주기")
            print("  /threads              최근 대화 목록")
            print("  /exit                 종료")
            continue
        if line == "/new":
            cur_tid = None
            print("새 대화를 시작합니다.")
            continue
        if line.startswith("/mode"):
            parts = line.split()
            if len(parts) >= 2 and parts[1] in OPTIMIZATION_MODES:
                cur_mode = parts[1]
                print(f"조사 모드 변경: {cur_mode} ({OPTIMIZATION_MODES[cur_mode]})")
            else:
                print(f"현재 모드: {cur_mode} (가능: {', '.join(OPTIMIZATION_MODES)})")
            continue
        if line == "/trend":
            _handle_trend(client, [])
            continue
        if line.startswith("/tts "):
            txt = line[5:].strip()
            if txt:
                with tempfile.NamedTemporaryFile(suffix=".mp3", delete=False) as tf:
                    tmp = Path(tf.name)
                try:
                    client.text_to_speech(txt, tmp)
                    _play_audio(tmp)
                finally:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            continue
        if line == "/threads":
            _handle_threads(client, [])
            continue
        try:
            _run_turn(client, line, thread_id=cur_tid, mode=cur_mode)
            cur_tid = client.get_last_thread_id() or cur_tid
        except EeumAPIError as exc:
            print(_c(f"오류: {exc}", "31", sys.stderr), file=sys.stderr)
        print()


def _handle_trend(client: EeumClient, rest: List[str]) -> int:
    p = argparse.ArgumentParser(prog="eeum trend", description="실시간 트렌드 키워드 조회 (무로그인)")
    p.add_argument("--json", dest="as_json", action="store_true")
    ns = p.parse_args(rest)
    data = client.get_trends()
    if ns.as_json:
        print(json.dumps(data, ensure_ascii=False, indent=2))
        return 0
    upd = data.get("updated_at") or ""
    print(_c("실시간 트렌드 키워드", "1;36", sys.stdout) + (f"  {_c(upd, '2', sys.stdout)}" if upd else ""))
    for item in data.get("keywords") or []:
        st = item.get("status")
        badge = f" [{st}]" if st else ""
        print(f"  {int(item['rank']):2d}. {item['keyword']}{_c(badge, '33', sys.stdout)}")
    return 0


def _handle_tts(client: EeumClient, rest: List[str]) -> int:
    p = argparse.ArgumentParser(prog="eeum tts", description="NC 바르코 한국어 TTS 음성 합성 (무로그인 MP3)")
    p.add_argument("text", nargs="*", help="합성할 텍스트 (생략 시 stdin 읽기)")
    p.add_argument("-o", "--output", default="eeum_tts.mp3", help="저장할 MP3 파일 경로 (기본: eeum_tts.mp3)")
    p.add_argument("--voice", default="mina", help=f"화자 선택 ({', '.join(TTS_VOICES)})")
    p.add_argument("--speed", type=float, default=1.0, help="재생 속도 (기본: 1.0)")
    p.add_argument("--play", action="store_true", help="생성 후 즉시 재생 (macOS afplay / ffplay)")
    p.add_argument("--list-voices", action="store_true", help="사용 가능한 화자 목록 보기")
    ns = p.parse_args(rest)

    if ns.list_voices:
        for k, v in TTS_VOICES.items():
            print(f"  {k:10s}  {v['name']:10s}  {v['description']}  ({v['uuid']})")
        return 0

    text = " ".join(ns.text).strip()
    if not text and not sys.stdin.isatty():
        text = sys.stdin.read().strip()
    if not text:
        print("합성할 텍스트를 입력하세요. 예: eeum tts '안녕하세요' -o hello.mp3", file=sys.stderr)
        return 1

    saved = client.text_to_speech(text, Path(ns.output), voice=ns.voice, speed=ns.speed)
    print(f"TTS 저장 완료: {saved} ({saved.stat().st_size:,} bytes, voice={ns.voice})")
    if ns.play:
        _play_audio(saved)
    return 0


def _handle_threads(client: EeumClient, rest: List[str]) -> int:
    p = argparse.ArgumentParser(prog="eeum threads", description="대화 스레드 목록 조회")
    p.add_argument("-n", "--limit", type=int, default=20)
    p.add_argument("--json", dest="as_json", action="store_true")
    ns = p.parse_args(rest)
    try:
        res = client.list_threads(limit=ns.limit)
        items = res.get("items") or res.get("threads") or []
    except EeumAPIError:
        items = []
    if not items:
        items = (client.load_state().get("recent_threads") or [])[: ns.limit]
    if ns.as_json:
        print(json.dumps(items, ensure_ascii=False, indent=2))
        return 0
    if not items:
        print("저장된 대화 스레드가 없습니다.")
        return 0
    for idx, it in enumerate(items, 1):
        tid = it.get("id") or it.get("thread_id") or "-"
        title = it.get("title") or "(제목 없음)"
        print(f"  {idx:2d}. {title}  {_c(str(tid), '2', sys.stdout)}")
    return 0


def _read_clipboard() -> str:
    if sys.platform == "darwin" and shutil.which("pbpaste"):
        return subprocess.check_output(["pbpaste"], text=True)
    if os.name == "nt":
        return subprocess.check_output(["powershell", "-NoProfile", "-Command", "Get-Clipboard"], text=True)
    for cmd in (["wl-paste"], ["xclip", "-selection", "clipboard", "-o"], ["xsel", "--clipboard", "--output"]):
        if shutil.which(cmd[0]):
            return subprocess.check_output(cmd, text=True)
    raise RuntimeError("클립보드 읽기 도구를 찾지 못했습니다.")


def _handle_auth(client: EeumClient, rest: List[str]) -> int:
    p = argparse.ArgumentParser(prog="eeum auth", description="세션/쿠키 관리")
    p.add_argument("action", nargs="?", default="status", choices=["status", "set-cookie", "import-curl", "logout"])
    p.add_argument("value", nargs="?", help="쿠키 또는 cURL 문자열")
    p.add_argument("--clipboard", action="store_true", help="클립보드에서 자동 읽기")
    ns = p.parse_args(rest)

    if ns.action == "status":
        client.ensure_session()
        names = sorted({c.name for c in client.cookie_jar})
        print(f"세션 쿠키 파일 : {client.cookie_path}")
        print(f"보유 쿠키      : {', '.join(names) if names else '(없음)'}")
        return 0
    if ns.action == "logout":
        client.clear_session()
        print("세션 쿠키를 초기화했습니다.")
        return 0
    if ns.clipboard:
        raw = _read_clipboard()
    else:
        raw = ns.value or (sys.stdin.read() if not sys.stdin.isatty() else input("쿠키/cURL을 붙여넣으세요: "))
    cookie_val = extract_cookie_from_curl(raw) if ns.action == "import-curl" else raw.strip()
    if not cookie_val:
        print("쿠키를 찾지 못했습니다.", file=sys.stderr)
        return 1
    client.set_raw_cookie_header(cookie_val)
    print("쿠키를 저장했습니다.")
    return 0


def _handle_mcp(rest: List[str]) -> int:
    if not rest:
        return EeumMCPServer().serve_stdio()
    p = argparse.ArgumentParser(prog="eeum mcp", description="MCP 서버 실행 및 AI 클라이언트 자동 등록")
    sub = p.add_subparsers(dest="mcp_cmd")
    p_in = sub.add_parser("install", help="Claude Desktop/Cursor/Claude Code/Antigravity에 MCP 자동 등록")
    p_in.add_argument("targets", nargs="*", help="특정 클라이언트만 지정 (생략 시 자동 감지)")
    p_un = sub.add_parser("uninstall", help="MCP 등록 해제")
    p_un.add_argument("targets", nargs="*")
    sub.add_parser("status", help="클라이언트별 등록 상태 확인")
    ns = p.parse_args(rest)
    if ns.mcp_cmd == "install":
        for label, status, detail in install_mcp_clients(ns.targets or None):
            print(f"  [{status}] {label}: {detail}")
        return 0
    if ns.mcp_cmd == "uninstall":
        res = uninstall_mcp_clients(ns.targets or None)
        if not res:
            print("등록된 eeumcube MCP 설정이 없습니다.")
        for label, status, detail in res:
            print(f"  [{status}] {label}: {detail}")
        return 0
    if ns.mcp_cmd == "status":
        for label, reg, path in mcp_clients_status():
            mark = "등록됨" if reg else "미등록"
            print(f"  {label:16s} : {mark}  ({path})")
        return 0
    return EeumMCPServer().serve_stdio()


def main(argv: Optional[List[str]] = None) -> int:
    args_list = list(sys.argv[1:] if argv is None else argv)
    try:
        if args_list and args_list[0] in SUBCOMMANDS:
            sub = args_list[0]
            rest = args_list[1:]
            if sub == "trend":
                return _handle_trend(EeumClient(), rest)
            if sub == "tts":
                return _handle_tts(EeumClient(), rest)
            if sub in ("threads", "ls"):
                return _handle_threads(EeumClient(), rest)
            if sub == "history":
                p = argparse.ArgumentParser(prog="eeum history", description="스레드 메시지 조회")
                p.add_argument("thread_id", nargs="?")
                ns = p.parse_args(rest)
                c = EeumClient()
                tid = ns.thread_id or c.get_last_thread_id()
                if not tid:
                    print("조회할 thread_id가 없습니다.", file=sys.stderr)
                    return 1
                print(json.dumps(c.get_thread_items(tid), ensure_ascii=False, indent=2))
                return 0
            if sub == "rename":
                p = argparse.ArgumentParser(prog="eeum rename")
                p.add_argument("thread_id")
                p.add_argument("title", nargs="+")
                ns = p.parse_args(rest)
                EeumClient().rename_thread(ns.thread_id, " ".join(ns.title))
                print("제목을 변경했습니다.")
                return 0
            if sub in ("delete", "rm"):
                p = argparse.ArgumentParser(prog="eeum delete")
                p.add_argument("thread_id")
                ns = p.parse_args(rest)
                EeumClient().delete_thread(ns.thread_id)
                print(f"삭제 완료: {ns.thread_id}")
                return 0
            if sub == "auth":
                return _handle_auth(EeumClient(), rest)
            if sub == "serve":
                p = argparse.ArgumentParser(prog="eeum serve", description="OpenAI 호환 서버 (/v1/chat/completions + /v1/audio/speech)")
                p.add_argument("--host", default=DEFAULT_HOST)
                p.add_argument("--port", type=int, default=DEFAULT_PORT)
                p.add_argument("--api-key", default=None)
                ns = p.parse_args(rest)
                return run_server(host=ns.host, port=ns.port, api_key=ns.api_key)
            if sub == "mcp":
                return _handle_mcp(rest)
            if sub == "chat":
                p = argparse.ArgumentParser(prog="eeum chat")
                p.add_argument("-c", "--continue", dest="cont", action="store_true")
                p.add_argument("--thread", dest="thread_id")
                p.add_argument("-m", "--mode", choices=list(OPTIMIZATION_MODES), default="auto")
                ns = p.parse_args(rest)
                c = EeumClient()
                tid = ns.thread_id or (c.get_last_thread_id() if ns.cont else None)
                return _run_repl(c, thread_id=tid, mode=ns.mode)

        parser = argparse.ArgumentParser(
            prog="eeum",
            description="Daum/Kakao 이음큐브 (https://eeumcube.daum.net) Zero-Dependency CLI · OpenAI Server · MCP",
            formatter_class=argparse.RawDescriptionHelpFormatter,
            epilog=(
                "사용 예시:\n"
                '  eeum "오늘 서울 날씨 어때?"             단발성 질문 (무로그인)\n'
                '  eeum -m quality "2026 AI 트렌드 분석"   깊은 조사(Deep Research) 모드\n'
                "  eeum trend                             실시간 트렌드 키워드 (무로그인)\n"
                '  eeum tts "안녕하세요" -o hi.mp3 --play  NC 바르코 한국어 무료 TTS\n'
                "  eeum serve --port 8788                 OpenAI 호환 서버 (Chat + /v1/audio/speech)\n"
                "  eeum mcp                               stdio MCP 서버\n"
            ),
        )
        parser.add_argument("-v", "--version", action="version", version=f"eeumcube-cli {__version__}")
        parser.add_argument("-c", "--continue", dest="cont", action="store_true", help="직전 대화 이어가기")
        parser.add_argument("--thread", dest="thread_id", help="특정 thread_id 지정")
        parser.add_argument("-m", "--mode", choices=list(OPTIMIZATION_MODES), default="auto", help="조사 모드 (auto|speed|balanced|quality)")
        parser.add_argument("-f", "--attach", dest="attachments", action="append", default=[], help="첨부 파일 경로")
        parser.add_argument("--no-progress", action="store_true", help="진행 상태 표시 숨김")
        parser.add_argument("--json", dest="as_json", action="store_true", help="JSON 출력")
        parser.add_argument("--base-url", default=BASE_URL, help=argparse.SUPPRESS)
        parser.add_argument("prompt", nargs="*", help="질문 또는 서브커맨드 (chat, trend, tts, threads, history, auth, serve, mcp)")
        ns = parser.parse_args(args_list)

        client = EeumClient(base_url=ns.base_url)
        tid = ns.thread_id or (client.get_last_thread_id() if ns.cont else None)
        stdin_txt = sys.stdin.read().strip() if not sys.stdin.isatty() else ""
        prompt_arg = " ".join(ns.prompt).strip()
        full_prompt = f"{prompt_arg}\n\n{stdin_txt}".strip() if (prompt_arg and stdin_txt) else (prompt_arg or stdin_txt)
        attachments = [Path(x) for x in ns.attachments]

        if not full_prompt and not attachments:
            return _run_repl(client, thread_id=tid, mode=ns.mode)

        return _run_turn(
            client,
            prompt=full_prompt,
            thread_id=tid,
            mode=ns.mode,
            attach_files=attachments or None,
            as_json=ns.as_json,
            show_progress=not ns.no_progress,
        )
    except KeyboardInterrupt:
        return 130
    except EeumAPIError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
