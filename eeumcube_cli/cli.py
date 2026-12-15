"""CLI entrypoint for eeumcube-cli (이음큐브 https://eeumcube.daum.net)."""

from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import tempfile
import webbrowser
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
    read_firefox_cookies,
)
from .mcp_server import EeumMCPServer, install_mcp_clients, mcp_clients_status, uninstall_mcp_clients
from .server import DEFAULT_HOST, DEFAULT_PORT, run_server
from .service import (
    STDERR_LOG,
    STDOUT_LOG,
    install_service,
    service_status,
    start_service,
    stop_service,
    uninstall_service,
)

SUBCOMMANDS = {"chat", "trend", "tts", "threads", "ls", "history", "rename", "delete", "rm", "auth", "serve", "service", "mcp"}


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


_JELLY_LINES = (
    "      ▄████▄      ",
    "    ▄████████▄    ",
    "   █████▀▀█████   ",
    "  ████▀    ▀████  ",
    " █████▄    ▄█████ ",
    " ████████████████ ",
    "  ▀██▀ ▀██▀ ▀██▀  ",
)

# 2D color anchors (x in [0,1], y in [0,1]) matching the official EumCube jellyfish gradient
_JELLY_ANCHORS = (
    (0.45, 0.05, (255, 34, 72)),   # top crimson-pink
    (0.88, 0.35, (255, 132, 24)),  # upper-right orange
    (0.95, 0.72, (74, 206, 146)),  # lower-right mint-green
    (0.82, 0.98, (44, 195, 206)),  # bottom-right cyan
    (0.50, 0.98, (42, 150, 253)),  # bottom-center blue
    (0.12, 0.92, (164, 114, 248)), # bottom-left violet
    (0.10, 0.48, (224, 58, 138)),  # mid-left magenta
)


def _jelly_rgb(nx: float, ny: float) -> tuple:
    wr = wg = wb = wsum = 0.0
    for ax, ay, (r, g, b) in _JELLY_ANCHORS:
        d2 = (nx - ax) ** 2 + (ny - ay) ** 2
        w = 1.0 / (d2 + 0.06)
        wr += r * w
        wg += g * w
        wb += b * w
        wsum += w
    return int(round(wr / wsum)), int(round(wg / wsum)), int(round(wb / wsum))


def render_jelly_logo(use_color: bool = True) -> List[str]:
    """Render the EumCube rainbow jellyfish emblem with crisp foreground-only TrueColor half-blocks."""
    rows = len(_JELLY_LINES)
    cols = max(len(r) for r in _JELLY_LINES)
    out: List[str] = []
    for y, line in enumerate(_JELLY_LINES):
        ny = y / max(rows - 1, 1)
        if not use_color:
            out.append(line)
            continue
        parts: List[str] = []
        for x, ch in enumerate(line):
            if ch == " ":
                parts.append(" ")
            else:
                nx = x / max(cols - 1, 1)
                r, g, b = _jelly_rgb(nx, ny)
                parts.append(f"\033[38;2;{r};{g};{b}m{ch}\033[0m")
        out.append("".join(parts))
    return out


_MODE_ALIASES = {
    "1": "auto",
    "자동": "auto",
    "2": "speed",
    "빠르게": "speed",
    "low": "speed",
    "minimal": "speed",
    "3": "balanced",
    "균형": "balanced",
    "medium": "balanced",
    "4": "quality",
    "깊게": "quality",
    "high": "quality",
    "xhigh": "quality",
}


def _resolve_mode_choice(raw: str) -> Optional[str]:
    key = raw.strip().lower()
    if key in OPTIMIZATION_MODES:
        return key
    return _MODE_ALIASES.get(key)


def _prompt_mode_picker(current: str) -> str:
    keys = list(OPTIMIZATION_MODES.keys())
    print(_c(f"조사 모드 선택 (현재: {current})", "1;36", sys.stdout))
    for idx, k in enumerate(keys, 1):
        mark = _c(" ◀ 현재", "32", sys.stdout) if k == current else ""
        print(f"  {idx}. {k:9s} {OPTIMIZATION_MODES[k]}{mark}")
    try:
        choice = input(_c("번호/모드 입력 (Enter 취소): ", "2", sys.stdout)).strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return current
    if not choice:
        return current
    resolved = _resolve_mode_choice(choice)
    if resolved:
        print(_c(f"✓ 조사 모드 변경: {resolved} — {OPTIMIZATION_MODES[resolved]}", "32", sys.stdout))
        return resolved
    print(_c(f"알 수 없는 모드: {choice}", "33", sys.stdout))
    return current


def _run_repl(client: EeumClient, thread_id: Optional[str] = None, mode: str = "auto") -> int:
    use_color = not os.environ.get("NO_COLOR") and hasattr(sys.stdout, "isatty") and sys.stdout.isatty()
    logo_lines = render_jelly_logo(use_color=use_color)
    info = {
        2: f"  {_c('이음큐브 CLI', '1;36', sys.stdout)} {_c(f'v{__version__}', '2', sys.stdout)}",
        3: f"  {_c(f'모드: {mode} ({OPTIMIZATION_MODES.get(mode, mode)})', '2', sys.stdout)}",
        4: f"  {_c('/help 명령어 · /mode 조사모드 · /trend 트렌드 · /tts 음성', '2', sys.stdout)}",
    }
    print()
    for idx, ln in enumerate(logo_lines):
        print(f"  {ln}{info.get(idx, '')}")
    print()
    cur_tid = thread_id
    cur_mode = mode
    while True:
        mode_tag = _c(f"[{cur_mode}]", "35", sys.stdout) if cur_mode != "auto" else _c("[auto]", "2", sys.stdout)
        try:
            line = input(f"{_c('eeum', '1;34', sys.stdout)}{mode_tag}{_c('> ', '1;34', sys.stdout)}").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            return 0
        if not line:
            continue
        if line in ("/exit", "/quit", "/q"):
            return 0
        if line == "/help":
            print("  /new                        새 대화 시작")
            print("  /mode [번호|모드|한글]       조사 모드 선택 (인자 없이 입력 시 메뉴 표시)")
            print("  /trend                      실시간 트렌드 키워드 보기")
            print("  /tts <문장>                 NC 바르코 TTS로 바로 읽어주기")
            print("  /threads                    최근 대화 목록")
            print("  /exit                       종료")
            continue
        if line == "/new":
            cur_tid = None
            print("새 대화를 시작합니다.")
            continue
        if line == "/mode" or line.startswith("/mode "):
            arg = line[5:].strip()
            if not arg:
                cur_mode = _prompt_mode_picker(cur_mode)
            else:
                resolved = _resolve_mode_choice(arg)
                if resolved:
                    cur_mode = resolved
                    print(_c(f"✓ 조사 모드 변경: {cur_mode} — {OPTIMIZATION_MODES[cur_mode]}", "32", sys.stdout))
                else:
                    cur_mode = _prompt_mode_picker(cur_mode)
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
    p = argparse.ArgumentParser(prog="eeum auth", description="세션/로그인 쿠키 관리")
    p.add_argument(
        "action",
        nargs="?",
        default="status",
        choices=["status", "login", "set-cookie", "import-curl", "import-browser", "logout"],
    )
    p.add_argument("value", nargs="?", help="쿠키, cURL 문자열, 또는 브라우저 이름 (firefox)")
    p.add_argument("--clipboard", action="store_true", help="클립보드에서 자동 읽기")
    ns = p.parse_args(rest)

    if ns.action == "status":
        client.ensure_session()
        names = sorted({c.name for c in client.cookie_jar})
        print(f"세션 쿠키 파일 : {client.cookie_path}")
        print(f"보유 쿠키      : {', '.join(names) if names else '(없음)'}")
        return 0
    if ns.action == "login":
        login_url = "https://logins.daum.net/accounts/loginform.do?url=https%3A%2F%2Feeumcube.daum.net%2Fmoai%3Fw%3Dai"
        print(f"브라우저에서 이음큐브 로그인 페이지를 엽니다: {login_url}")
        print("로그인 후 개발자 도구(Network 탭 -> eeumcube.daum.net 요청 우클릭 -> Copy as cURL) 복사 뒤:")
        print("  eeum auth import-curl --clipboard")
        print("(Firefox/Zen 사용 시 바로 가져오기: eeum auth import-browser firefox)")
        try:
            webbrowser.open(login_url)
        except Exception:
            pass
        return 0
    if ns.action == "import-browser":
        browser = (ns.value or "firefox").strip().lower()
        if browser not in ("firefox", "zen"):
            print(
                f"'{browser}' 브라우저는 OS 키체인/App-Bound 암호화 때문에 외부 직접 읽기가 제한됩니다.\n"
                "브라우저에서 Copy as cURL 후 `eeum auth import-curl --clipboard`를 사용해 주세요.",
                file=sys.stderr,
            )
            return 1
        cookie_val = read_firefox_cookies(("eeumcube.daum.net", "daum.net"))
        if not cookie_val:
            print("Firefox/Zen 프로필에서 이음큐브(daum.net) 쿠키를 찾지 못했습니다.", file=sys.stderr)
            return 1
        client.set_raw_cookie_header(cookie_val)
        print("Firefox/Zen에서 이음큐브 쿠키를 가져와 저장했습니다.")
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


def _handle_service(rest: List[str]) -> int:
    p = argparse.ArgumentParser(
        prog="eeum service",
        description="백그라운드 상시 실행 관리 (macOS launchd / Linux systemd --user / Windows 작업 스케줄러)",
    )
    sub = p.add_subparsers(dest="svc_cmd")
    p_in = sub.add_parser("install", help="백그라운드 서비스 등록 및 즉시 시작")
    p_in.add_argument("--host", default=DEFAULT_HOST)
    p_in.add_argument("--port", type=int, default=DEFAULT_PORT)
    p_in.add_argument("--api-key", default=None)
    sub.add_parser("uninstall", help="백그라운드 서비스 중지 및 제거")
    sub.add_parser("start", help="등록된 서비스 시작/재시작")
    sub.add_parser("stop", help="실행 중인 서비스 중지")
    sub.add_parser("status", help="서비스 상태 확인")
    p_logs = sub.add_parser("logs", help="서비스 로그 보기")
    p_logs.add_argument("-n", "--lines", type=int, default=40)

    ns = p.parse_args(rest or ["status"])
    cmd = ns.svc_cmd or "status"
    eeum_bin = Path(__file__).resolve().parent.parent / "bin" / "eeum"

    try:
        if cmd == "install":
            cfg = install_service(eeum_bin=eeum_bin, host=ns.host, port=ns.port, api_key=ns.api_key)
            print(f"백그라운드 서비스를 등록하고 시작했습니다: {cfg}")
            print(f"  - 엔드포인트: http://{ns.host}:{ns.port}/v1")
            print("  - 로그 확인 : eeum service logs")
            return 0
        if cmd == "uninstall":
            removed = uninstall_service()
            print("백그라운드 서비스를 제거했습니다." if removed else "등록된 서비스가 없습니다.")
            return 0
        if cmd == "start":
            start_service()
            print("서비스를 시작했습니다.")
            return 0
        if cmd == "stop":
            stop_service()
            print("서비스를 중지했습니다.")
            return 0
        if cmd == "status":
            st = service_status()
            print(f"플랫폼      : {st['backend']}")
            print(f"서비스 라벨 : {st['label']}")
            print(f"등록 여부   : {'등록됨' if st['installed'] else '미등록'}")
            pid_s = f" (PID {st['pid']})" if st.get("pid") else ""
            print(f"실행 상태   : {'실행 중' + pid_s if st['running'] else '중지됨'}")
            print(f"설정 경로   : {st['config_path']}")
            print(f"로그 파일   : {st['stdout_log']}")
            return 0
        if cmd == "logs":
            shown = False
            for label, path in [("stdout", STDOUT_LOG), ("stderr", STDERR_LOG)]:
                if path.exists():
                    lines = path.read_text(encoding="utf-8", errors="replace").splitlines()
                    if lines:
                        shown = True
                        print(_c(f"=== {label}: {path} ===", "1;36", sys.stdout))
                        print("\n".join(lines[-ns.lines :]))
            if not shown:
                print("아직 생성된 서비스 로그가 없습니다.")
            return 0
    except RuntimeError as exc:
        print(f"오류: {exc}", file=sys.stderr)
        return 1
    return 1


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
            if sub == "service":
                return _handle_service(rest)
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
