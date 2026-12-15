"""Zero-dependency HTTP/SSE client for 이음큐브 (https://eeumcube.daum.net/moai?w=ai)."""

from __future__ import annotations

import base64
import http.cookiejar
import json
import mimetypes
import os
import re
import shutil
import sqlite3
import tempfile
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

BASE_URL = "https://eeumcube.daum.net"
GATEWAY_URL = "https://gateway.daum.net"
PROFILE = "AURORA_CHAT"
USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)

OPTIMIZATION_MODES: Dict[str, str] = {
    "auto": "자동 (질문에 맞춰 빠르게·균형 선택)",
    "speed": "빠르게 (짧은 조사)",
    "balanced": "균형 (기본 깊이)",
    "quality": "깊게 (더 많은 조사)",
}

TTS_VOICES: Dict[str, Dict[str, str]] = {
    "mina": {
        "uuid": "cbd32a31-229b-5274-b4db-ada01389cf9b",
        "name": "미나(중립)",
        "description": "여성, 청년, 중음, 맑음, 부드러운",
    },
    "marceline": {
        "uuid": "4e1a0253-2c79-5d61-92fd-c7195fd7e5aa",
        "name": "마르셀린(중립)",
        "description": "여성, 청년, 중음, 맑음, 차분한",
    },
    "leila": {
        "uuid": "8c02e41a-0e48-5187-801d-3a9dcd9f13c7",
        "name": "레일라(중립)",
        "description": "여성, 중년, 저음, 얇음, 차분한",
    },
    "lucas": {
        "uuid": "d0ce44e4-2940-5e53-943b-3c65e992ea88",
        "name": "루카스(중립)",
        "description": "남성, 청년, 저음, 맑음, 부드러운",
    },
    "mathias": {
        "uuid": "bf8ec214-eab6-5e38-823b-44bcec74faf4",
        "name": "마티아스(중립)",
        "description": "남성, 중년, 저음, 맑음, 부드러운",
    },
}

ACTIVITY_LABELS: Dict[str, str] = {
    "understanding": "질문을 이해하고 있어요",
    "searching": "웹에서 자료를 찾고 있어요",
    "reading": "관련 문서를 읽고 있어요",
    "analyzing": "내용을 정리하고 있어요",
    "writing": "답변을 작성하고 있어요",
    "finishing": "답변을 마무리하고 있어요",
}


class EeumAPIError(RuntimeError):
    def __init__(self, message: str, status: Optional[int] = None, payload: Any = None) -> None:
        super().__init__(message)
        self.status = status
        self.payload = payload


@dataclass
class EeumChatResult:
    thread_id: str = ""
    item_id: str = ""
    text: str = ""
    sources: List[Dict[str, str]] = field(default_factory=list)
    status: str = ""
    discarded: bool = False
    error: Optional[str] = None


def get_default_config_dir() -> Path:
    env_dir = os.environ.get("EEUM_CONFIG_DIR")
    if env_dir:
        return Path(env_dir).expanduser()
    if os.name == "nt":
        base = Path(os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming"))
        return base / "eeumcube-cli"
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else (Path.home() / ".config")
    return base / "eeumcube-cli"


def _atomic_write_text(path: Path, text: str, mode: int = 0o600) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        try:
            os.chmod(tmp_path, mode)
        except OSError:
            pass
        os.replace(tmp_path, path)
    except Exception:
        try:
            tmp_path.unlink()
        except OSError:
            pass
        raise


def _encode_multipart(
    boundary: str,
    fields: Dict[str, str],
    files: List[Tuple[str, str, str, bytes]],
) -> bytes:
    chunks: List[bytes] = []
    b = boundary.encode("ascii")
    for k, v in fields.items():
        chunks.append(b"--" + b + b"\r\n")
        chunks.append(f'Content-Disposition: form-data; name="{k}"\r\n\r\n'.encode("utf-8"))
        chunks.append(v.encode("utf-8") + b"\r\n")
    for field_name, filename, content_type, data in files:
        safe_name = filename.replace('"', "_")
        chunks.append(b"--" + b + b"\r\n")
        chunks.append(
            f'Content-Disposition: form-data; name="{field_name}"; filename="{safe_name}"\r\n'.encode("utf-8")
        )
        chunks.append(f"Content-Type: {content_type}\r\n\r\n".encode("utf-8"))
        chunks.append(data + b"\r\n")
    chunks.append(b"--" + b + b"--\r\n")
    return b"".join(chunks)


def _split_utf8_chunks(text: str, max_bytes: int = 1150) -> List[str]:
    """Split text into chunks whose UTF-8 encoding does not exceed max_bytes."""
    cleaned = text.strip()
    if not cleaned:
        return []
    if len(cleaned.encode("utf-8")) <= max_bytes:
        return [cleaned]
    chunks: List[str] = []
    cur = ""
    cur_bytes = 0
    for sentence in re.split(r"(?<=[.!?。\n])\s+", cleaned):
        s_bytes = len(sentence.encode("utf-8"))
        if s_bytes <= max_bytes:
            if cur and cur_bytes + 1 + s_bytes > max_bytes:
                chunks.append(cur)
                cur = sentence
                cur_bytes = s_bytes
            else:
                cur = f"{cur} {sentence}".strip() if cur else sentence
                cur_bytes = len(cur.encode("utf-8"))
        else:
            if cur:
                chunks.append(cur)
                cur = ""
                cur_bytes = 0
            part = ""
            p_bytes = 0
            for ch in sentence:
                cb = len(ch.encode("utf-8"))
                if p_bytes + cb > max_bytes:
                    chunks.append(part)
                    part = ch
                    p_bytes = cb
                else:
                    part += ch
                    p_bytes += cb
            if part:
                cur = part
                cur_bytes = p_bytes
    if cur:
        chunks.append(cur)
    return chunks


def _extract_retry_delay(exc: urllib.error.HTTPError, err_body: str, attempt: int) -> float:
    """Respect Retry-After header or JSON retry_after_sec (e.g. upstream_at_capacity)."""
    if exc.headers:
        ra = exc.headers.get("Retry-After")
        if ra and ra.strip().isdigit():
            return min(float(ra.strip()), 20.0)
    try:
        parsed = json.loads(err_body)
        if isinstance(parsed, dict) and isinstance(parsed.get("retry_after_sec"), (int, float)):
            return min(max(float(parsed["retry_after_sec"]), 1.0), 20.0)
    except Exception:
        pass
    return min(2.0 * (2 ** attempt), 12.0)


def extract_cookie_from_curl(raw: str) -> str:
    """Extract Cookie header value from a browser Copy-as-cURL snippet."""
    for pat in (
        r"(?:-H|--header)\s+['\"]cookie:\s*([^'\"]+)['\"]",
        r"(?:-b|--cookie)\s+['\"]([^'\"]+)['\"]",
        r"(?:-H|--header)\s+\^\"cookie:\s*([^\"]+)\^\"",
    ):
        m = re.search(pat, raw, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    if "=" in raw and "\n" not in raw.strip():
        return raw.strip()
    return ""


def read_firefox_cookies(domains: Tuple[str, ...]) -> str:
    """Read unencrypted cookies for matching domains from local Firefox/Zen profiles (stdlib sqlite3 only)."""
    home = Path.home()
    roots = [
        home / "Library" / "Application Support" / "Firefox" / "Profiles",
        home / "Library" / "Application Support" / "zen" / "Profiles",
        home / ".mozilla" / "firefox",
        Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming")) / "Mozilla" / "Firefox" / "Profiles",
    ]
    db_files: List[Path] = []
    for root in roots:
        if root.is_dir():
            db_files.extend(sorted(root.glob("*/cookies.sqlite"), key=lambda p: p.stat().st_mtime, reverse=True))
    if not db_files:
        return ""
    pairs: Dict[str, str] = {}
    for db in db_files:
        tmp_dir = tempfile.mkdtemp(prefix="eeum_ff_")
        try:
            tmp_db = Path(tmp_dir) / "cookies.sqlite"
            shutil.copy2(db, tmp_db)
            for ext in ("-wal", "-shm"):
                side = Path(str(db) + ext)
                if side.is_file():
                    shutil.copy2(side, Path(str(tmp_db) + ext))
            conn = sqlite3.connect(str(tmp_db))
            try:
                cur = conn.cursor()
                for dom in domains:
                    cur.execute(
                        "SELECT name, value FROM moz_cookies WHERE host = ? OR host LIKE ?",
                        (dom, f"%.{dom.lstrip('.')}"),
                    )
                    for name, val in cur.fetchall():
                        if name and val and name not in pairs:
                            pairs[str(name)] = str(val)
            finally:
                conn.close()
        except Exception:
            continue
        finally:
            shutil.rmtree(tmp_dir, ignore_errors=True)
        if pairs:
            break
    return "; ".join(f"{k}={v}" for k, v in pairs.items())


def _extract_text_from_aurora_patches(patches: Any) -> Tuple[str, List[Dict[str, str]]]:
    """Best-effort text and citation extraction from Aurora stream patches."""
    texts: List[str] = []
    sources: List[Dict[str, str]] = []
    seen_urls: set = set()

    def walk(obj: Any) -> None:
        if isinstance(obj, dict):
            # Citation/link objects
            url = obj.get("url") or obj.get("href") or obj.get("link")
            title = obj.get("title") or obj.get("name") or obj.get("siteName") or ""
            if isinstance(url, str) and url.startswith(("http://", "https://")) and url not in seen_urls:
                seen_urls.add(url)
                sources.append({"title": str(title).strip() or url, "url": url})
            # Text delta fields in Aurora patches
            if obj.get("op") in ("append", "add", "replace") and isinstance(obj.get("value"), str):
                path_s = str(obj.get("path") or "")
                if any(k in path_s for k in ("text", "markdown", "content", "body")):
                    texts.append(obj["value"])
            for v in obj.values():
                walk(v)
        elif isinstance(obj, list):
            for it in obj:
                walk(it)

    walk(patches)
    return "".join(texts), sources


class EeumClient:
    """Zero-dependency client for Daum/Kakao 이음큐브 (eeumcube.daum.net)."""

    def __init__(
        self,
        base_url: str = BASE_URL,
        config_dir: Optional[Path] = None,
        timeout: int = 90,
        max_retries: int = 3,
    ) -> None:
        self.base_url = base_url.rstrip("/")
        self.config_dir = Path(config_dir) if config_dir else get_default_config_dir()
        self.cookie_path = self.config_dir / "cookies.txt"
        self.state_path = self.config_dir / "state.json"
        self.timeout = timeout
        self.max_retries = max_retries
        self._io_lock = threading.RLock()
        self.cookie_jar = http.cookiejar.MozillaCookieJar(str(self.cookie_path))
        self._load_cookies()
        self._opener = urllib.request.build_opener(urllib.request.HTTPCookieProcessor(self.cookie_jar))

    # ------------------------------------------------------------------
    # Cookie & state persistence
    # ------------------------------------------------------------------

    def _load_cookies(self) -> None:
        if self.cookie_path.is_file():
            try:
                self.cookie_jar.load(ignore_discard=True, ignore_expires=True)
            except Exception:
                pass

    def save_cookies(self) -> None:
        with self._io_lock:
            self.config_dir.mkdir(parents=True, exist_ok=True)
            self.cookie_jar.save(ignore_discard=True, ignore_expires=True)
            try:
                os.chmod(self.cookie_path, 0o600)
            except OSError:
                pass

    def has_session_cookie(self) -> bool:
        return any(c.name == "__Host-ai_sid" for c in self.cookie_jar)

    def ensure_session(self, force_refresh: bool = False) -> None:
        if not force_refresh and self.has_session_cookie():
            return
        req = urllib.request.Request(
            f"{self.base_url}/moai?w=ai",
            headers={
                "User-Agent": USER_AGENT,
                "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
                "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
            },
        )
        try:
            with self._opener.open(req, timeout=20) as resp:
                resp.read()
        except urllib.error.HTTPError as exc:
            try:
                raise EeumAPIError(f"세션 초기화 실패 (HTTP {exc.code})", status=exc.code) from exc
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
        except (urllib.error.URLError, TimeoutError, OSError) as exc:
            raise EeumAPIError(f"세션 초기화 네트워크 오류: {exc}") from exc
        self.save_cookies()

    def set_raw_cookie_header(self, raw_cookie: str) -> None:
        host = urllib.parse.urlparse(self.base_url).hostname or "eeumcube.daum.net"
        for pair in raw_cookie.split(";"):
            part = pair.strip()
            if "=" not in part:
                continue
            name, value = part.split("=", 1)
            name = name.strip()
            value = value.strip()
            if not name:
                continue
            domain = host if name.startswith("__Host-") else ".daum.net"
            cookie = http.cookiejar.Cookie(
                version=0,
                name=name,
                value=value,
                port=None,
                port_specified=False,
                domain=domain,
                domain_specified=(domain != host),
                domain_initial_dot=domain.startswith("."),
                path="/",
                path_specified=True,
                secure=True,
                expires=int(time.time()) + 86400 * 180,
                discard=False,
                comment=None,
                comment_url=None,
                rest={"HttpOnly": None},
                rfc2109=False,
            )
            self.cookie_jar.set_cookie(cookie)
        self.save_cookies()

    def clear_session(self) -> None:
        self.cookie_jar.clear()
        if self.cookie_path.exists():
            try:
                self.cookie_path.unlink()
            except OSError:
                pass

    def load_state(self) -> Dict[str, Any]:
        with self._io_lock:
            if not self.state_path.is_file():
                return {}
            try:
                data = json.loads(self.state_path.read_text(encoding="utf-8"))
                return data if isinstance(data, dict) else {}
            except Exception:
                return {}

    def save_state(self, state: Dict[str, Any]) -> None:
        with self._io_lock:
            _atomic_write_text(self.state_path, json.dumps(state, ensure_ascii=False, indent=2))

    def get_last_thread_id(self) -> Optional[str]:
        tid = self.load_state().get("last_thread_id")
        return str(tid) if tid else None

    def record_thread(self, thread_id: str, title: Optional[str] = None, turn: int = 1) -> None:
        st = self.load_state()
        st["last_thread_id"] = thread_id
        turns = st.get("thread_turns") if isinstance(st.get("thread_turns"), dict) else {}
        turns[thread_id] = turn
        st["thread_turns"] = turns
        recent = [r for r in (st.get("recent_threads") or []) if isinstance(r, dict) and r.get("id") != thread_id]
        recent.insert(0, {"id": thread_id, "title": (title or "")[:80], "updated_at": int(time.time())})
        st["recent_threads"] = recent[:50]
        self.save_state(st)

    def get_next_turn(self, thread_id: Optional[str]) -> int:
        if not thread_id:
            return 1
        turns = self.load_state().get("thread_turns") or {}
        return int(turns.get(thread_id) or 1) + 1

    # ------------------------------------------------------------------
    # Low-level HTTP helpers
    # ------------------------------------------------------------------

    def _api_headers(self, accept: str = "application/json", json_body: bool = False) -> Dict[str, str]:
        hdrs = {
            "User-Agent": USER_AGENT,
            "Origin": self.base_url,
            "Referer": f"{self.base_url}/moai?w=ai",
            "X-Requested-With": "XMLHttpRequest",
            "Accept": accept,
            "Accept-Language": "ko-KR,ko;q=0.9,en-US;q=0.8",
        }
        if json_body:
            hdrs["Content-Type"] = "application/json"
        return hdrs

    def _moai_url(self, path: str, params: Optional[Dict[str, Any]] = None) -> str:
        qs_dict: Dict[str, str] = {"profile": PROFILE}
        if params:
            for k, v in params.items():
                if v is not None and v != "":
                    qs_dict[k] = str(v)
        return f"{self.base_url}/ai/moai{path}?{urllib.parse.urlencode(qs_dict)}"

    def _request_json(
        self,
        method: str,
        url: str,
        body: Optional[Dict[str, Any]] = None,
        extra_headers: Optional[Dict[str, str]] = None,
    ) -> Any:
        data = json.dumps(body).encode("utf-8") if body is not None else None
        headers = self._api_headers(accept="application/json", json_body=(data is not None))
        if extra_headers:
            headers.update(extra_headers)
        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=data, headers=headers, method=method)
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    raw = resp.read().decode("utf-8", errors="replace").strip()
                    return json.loads(raw) if raw else {}
            except urllib.error.HTTPError as exc:
                try:
                    err_body = exc.read().decode("utf-8", errors="replace")
                    if exc.code in (429, 502, 503, 504) and attempt < self.max_retries:
                        time.sleep(_extract_retry_delay(exc, err_body, attempt))
                        continue
                    raise EeumAPIError(f"HTTP {exc.code} {method} {url}: {err_body[:240]}", status=exc.code, payload=err_body) from exc
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    time.sleep(min(1.0 * (2 ** attempt), 6.0))
                    continue
                raise EeumAPIError(f"네트워크 오류: {exc}") from exc
        raise EeumAPIError("요청 재시도 횟수를 초과했습니다.")

    # ------------------------------------------------------------------
    # Chat / SSE streaming
    # ------------------------------------------------------------------

    def chat(
        self,
        text: str,
        thread_id: Optional[str] = None,
        turn: Optional[int] = None,
        optimization_mode: str = "auto",
        file_ids: Optional[List[str]] = None,
        on_delta: Optional[Callable[[str], None]] = None,
        on_status: Optional[Callable[[str], None]] = None,
    ) -> EeumChatResult:
        self.ensure_session()
        req_turn = turn if turn is not None else self.get_next_turn(thread_id)
        payload: Dict[str, Any] = {
            "q": text,
            "turn": req_turn,
            "delivery": "delta",
            "keep_running": True,
        }
        if optimization_mode and optimization_mode in OPTIMIZATION_MODES:
            payload["optimization_mode"] = optimization_mode
        if thread_id:
            payload["thread_id"] = thread_id
        if file_ids:
            payload["file_ids"] = file_ids

        url = self._moai_url("/stream")
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        headers = self._api_headers(accept="text/event-stream", json_body=True)

        result = EeumChatResult(thread_id=thread_id or "")
        streamed_chunks: List[str] = []
        seen_urls: set = set()
        last_activity = ""

        for attempt in range(self.max_retries + 1):
            req = urllib.request.Request(url, data=body, headers=headers, method="POST")
            try:
                with self._opener.open(req, timeout=self.timeout) as resp:
                    cur_event = ""
                    data_lines: List[str] = []

                    def dispatch_event(ev_name: str, raw_data: str) -> None:
                        nonlocal last_activity
                        if not raw_data:
                            return
                        try:
                            d = json.loads(raw_data)
                        except json.JSONDecodeError:
                            return
                        if not isinstance(d, dict):
                            return

                        if ev_name == "thread" and d.get("thread_id"):
                            result.thread_id = str(d["thread_id"])
                            return

                        if ev_name == "snapshot":
                            if d.get("thread_id") and not result.thread_id:
                                result.thread_id = str(d["thread_id"])
                            if d.get("item_id"):
                                result.item_id = str(d["item_id"])
                            if d.get("status"):
                                result.status = str(d["status"])
                            if d.get("answer_discarded"):
                                result.discarded = True
                            act = d.get("activity")
                            if isinstance(act, dict) and act.get("code"):
                                code = str(act["code"])
                                if code != last_activity:
                                    last_activity = code
                                    if on_status:
                                        on_status(ACTIVITY_LABELS.get(code, code))
                            aur = d.get("aurora")
                            if isinstance(aur, dict):
                                patch_text, patch_sources = _extract_text_from_aurora_patches(
                                    aur.get("patches") or aur.get("state") or []
                                )
                                for src in patch_sources:
                                    if src["url"] not in seen_urls:
                                        seen_urls.add(src["url"])
                                        result.sources.append(src)
                                if patch_text:
                                    streamed_chunks.append(patch_text)
                                    if on_delta:
                                        on_delta(patch_text)
                            return

                        if ev_name == "thread.item.done":
                            item = d.get("item")
                            if isinstance(item, dict) and item.get("type") == "assistant_message":
                                if item.get("thread_id"):
                                    result.thread_id = str(item["thread_id"])
                                if item.get("id"):
                                    result.item_id = str(item["id"])
                                parts: List[str] = []
                                for c in item.get("content") or []:
                                    if isinstance(c, dict) and c.get("type") == "output_text" and c.get("text"):
                                        parts.append(str(c["text"]))
                                final_txt = "".join(parts)
                                if final_txt:
                                    already = "".join(streamed_chunks)
                                    if on_delta and not already:
                                        on_delta(final_txt)
                                    elif on_delta and final_txt.startswith(already) and len(final_txt) > len(already):
                                        on_delta(final_txt[len(already) :])
                                    result.text = final_txt

                    for raw_line in resp:
                        line = raw_line.decode("utf-8", errors="replace").rstrip("\r\n")
                        if not line:
                            if data_lines:
                                dispatch_event(cur_event, "\n".join(data_lines))
                                data_lines = []
                            cur_event = ""
                            continue
                        if line.startswith(":"):
                            continue
                        if line.startswith("event:"):
                            cur_event = line[6:].strip()
                        elif line.startswith("data:"):
                            data_lines.append(line[5:].lstrip())
                    if data_lines:
                        dispatch_event(cur_event, "\n".join(data_lines))
                break
            except urllib.error.HTTPError as exc:
                try:
                    err_txt = exc.read().decode("utf-8", errors="replace")
                    if exc.code in (429, 502, 503, 504) and attempt < self.max_retries:
                        delay = _extract_retry_delay(exc, err_txt, attempt)
                        if on_status:
                            on_status(f"서버 혼잡(HTTP {exc.code})으로 {delay:.0f}초 후 재시도 중...")
                        time.sleep(delay)
                        continue
                    if exc.code == 403 and "anon_quota_exceeded" in err_txt:
                        raise EeumAPIError(
                            "이음큐브 익명 무료 채팅 한도(5회)에 도달했습니다. "
                            "`eeum auth login`으로 로그인 후 `eeum auth import-curl --clipboard`로 쿠키를 등록해 주세요. "
                            "(참고: `eeum trend`, `eeum tts`는 무로그인으로 계속 사용 가능합니다.)",
                            status=403,
                            payload=err_txt,
                        ) from exc
                    raise EeumAPIError(f"스트림 오류 (HTTP {exc.code}): {err_txt[:240]}", status=exc.code, payload=err_txt) from exc
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            except (urllib.error.URLError, TimeoutError, OSError) as exc:
                if attempt < self.max_retries:
                    time.sleep(min(1.5 * (2 ** attempt), 8.0))
                    continue
                raise EeumAPIError(f"스트림 네트워크 오류: {exc}") from exc

        if not result.text and streamed_chunks:
            result.text = "".join(streamed_chunks)
        if result.discarded and not result.text:
            result.error = "이음큐브가 해당 질문에 대한 응답을 생성하지 않았습니다 (answer_discarded)."
        if result.thread_id:
            self.record_thread(result.thread_id, title=text if req_turn == 1 else None, turn=req_turn)
        self.save_cookies()
        return result

    # ------------------------------------------------------------------
    # Thread management
    # ------------------------------------------------------------------

    def list_threads(self, limit: int = 20) -> Dict[str, Any]:
        self.ensure_session()
        res = self._request_json("GET", self._moai_url("/threads", {"limit": limit}))
        return res if isinstance(res, dict) else {"items": []}

    def get_thread_items(self, thread_id: str) -> Any:
        self.ensure_session()
        tid = urllib.parse.quote(thread_id, safe="")
        return self._request_json("GET", self._moai_url(f"/threads/{tid}/items", {"stream_format": "aurora"}))

    def rename_thread(self, thread_id: str, title: str) -> Any:
        self.ensure_session()
        tid = urllib.parse.quote(thread_id, safe="")
        return self._request_json("PATCH", self._moai_url(f"/threads/{tid}/title"), body={"title": title})

    def delete_thread(self, thread_id: str) -> Any:
        self.ensure_session()
        tid = urllib.parse.quote(thread_id, safe="")
        return self._request_json("DELETE", self._moai_url(f"/threads/{tid}"))

    def cancel_thread(self, thread_id: str) -> Any:
        self.ensure_session()
        tid = urllib.parse.quote(thread_id, safe="")
        return self._request_json("POST", self._moai_url(f"/threads/{tid}/cancel"), body={})

    # ------------------------------------------------------------------
    # Realtime Trends (No login required!)
    # ------------------------------------------------------------------

    def get_trends(self) -> Dict[str, Any]:
        """Fetch live Daum/EumCube realtime trending keywords via JWT ticket."""
        self.ensure_session()
        t_res = self._request_json("POST", f"{self.base_url}/ai/moai/trend/ticket", body={})
        ticket = t_res.get("ticket") if isinstance(t_res, dict) else None
        if not ticket:
            raise EeumAPIError(f"트렌드 티켓 발급 실패: {t_res}")
        req = urllib.request.Request(
            f"{GATEWAY_URL}/realtime-trend/web-v1/keywords",
            headers={
                "User-Agent": USER_AGENT,
                "Origin": self.base_url,
                "Referer": f"{self.base_url}/",
                "Authorization": f"Bearer {ticket}",
            },
        )
        try:
            with urllib.request.urlopen(req, timeout=15) as resp:
                data = json.loads(resp.read().decode("utf-8", errors="replace"))
        except urllib.error.HTTPError as exc:
            try:
                raise EeumAPIError(f"트렌드 조회 실패 (HTTP {exc.code})", status=exc.code) from exc
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
        items = []
        for idx, raw in enumerate(data.get("data") or [], 1):
            if not isinstance(raw, dict):
                continue
            kw = (raw.get("expandedKeyword") or raw.get("keyword") or "").strip()
            if kw:
                items.append(
                    {
                        "rank": raw.get("displayRank") or idx,
                        "keyword": kw,
                        "status": raw.get("status") or "",
                    }
                )
        return {"updated_at": data.get("updatedAt") or "", "keywords": items}

    # ------------------------------------------------------------------
    # NC Varco Voice Korean TTS (No login required!)
    # ------------------------------------------------------------------

    def resolve_voice_uuid(self, voice: str) -> str:
        v = (voice or "mina").strip().lower()
        if v in TTS_VOICES:
            return TTS_VOICES[v]["uuid"]
        # Allow OpenAI voice aliases (alloy, nova, echo, onyx, shimmer)
        aliases = {
            "alloy": "mina",
            "nova": "marceline",
            "shimmer": "leila",
            "echo": "lucas",
            "onyx": "mathias",
        }
        if v in aliases:
            return TTS_VOICES[aliases[v]]["uuid"]
        # Direct UUID
        if re.fullmatch(r"[0-9a-f-]{36}", v):
            return v
        return TTS_VOICES["mina"]["uuid"]

    def text_to_speech_bytes(self, text: str, voice: str = "mina", speed: float = 1.0) -> bytes:
        """Synthesize Korean MP3 audio using EumCube's free NC Varco TTS gateway."""
        self.ensure_session()
        voice_uuid = self.resolve_voice_uuid(voice)
        chunks = _split_utf8_chunks(text, max_bytes=1150)
        if not chunks:
            raise EeumAPIError("합성할 텍스트가 비어 있습니다.")

        audio_parts: List[bytes] = []
        for chunk in chunks:
            t_res = self._request_json("POST", f"{self.base_url}/ai/moai/tts/ticket", body={})
            ticket = t_res.get("ticket") if isinstance(t_res, dict) else None
            if not ticket:
                raise EeumAPIError(f"TTS 티켓 발급 실패: {t_res}")
            body = json.dumps(
                {
                    "text": chunk,
                    "voice": voice_uuid,
                    "language": "korean",
                    "properties": {"speed": float(speed), "pitch": 1},
                    "media_type": "mp3",
                },
                ensure_ascii=False,
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{GATEWAY_URL}/media/voice-tts/v1/tts",
                data=body,
                headers={
                    "User-Agent": USER_AGENT,
                    "Origin": self.base_url,
                    "Referer": f"{self.base_url}/",
                    "Content-Type": "application/json",
                    "Authorization": f"Bearer {ticket}",
                },
                method="POST",
            )
            try:
                with urllib.request.urlopen(req, timeout=30) as resp:
                    res = json.loads(resp.read().decode("utf-8", errors="replace"))
            except urllib.error.HTTPError as exc:
                try:
                    err = exc.read().decode("utf-8", errors="replace")
                    raise EeumAPIError(f"TTS 합성 실패 (HTTP {exc.code}): {err[:200]}", status=exc.code) from exc
                finally:
                    try:
                        exc.close()
                    except Exception:
                        pass
            b64 = ((res.get("data") or {}).get("audio")) if isinstance(res, dict) else None
            if not b64:
                raise EeumAPIError(f"TTS 응답에 오디오 데이터가 없습니다: {res}")
            audio_parts.append(base64.b64decode(b64))
        return b"".join(audio_parts)

    def text_to_speech(
        self,
        text: str,
        output_path: Path,
        voice: str = "mina",
        speed: float = 1.0,
    ) -> Path:
        mp3 = self.text_to_speech_bytes(text, voice=voice, speed=speed)
        out = Path(output_path).expanduser()
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_bytes(mp3)
        return out

    # ------------------------------------------------------------------
    # File / Artifact upload
    # ------------------------------------------------------------------

    def upload_file(self, file_path: Path) -> Dict[str, Any]:
        self.ensure_session()
        path = Path(file_path).expanduser()
        if not path.is_file():
            raise EeumAPIError(f"파일을 찾을 수 없습니다: {path}")
        t_res = self._request_json(
            "POST",
            f"{self.base_url}/ai/moai/file/ticket",
            body={"file_count": 1},
        )
        items = (t_res.get("items") or []) if isinstance(t_res, dict) else []
        if not items or not isinstance(items[0], dict):
            raise EeumAPIError(f"파일 업로드 티켓 발급 실패: {t_res}")
        tk = items[0]
        file_id = str(tk.get("file_id") or "")
        token = str(tk.get("token") or "")
        gw_ticket = str(tk.get("gateway_ticket") or "")
        if not (file_id and token and gw_ticket):
            raise EeumAPIError(f"파일 업로드 티켓 필드가 누락되었습니다: {tk}")

        raw_bytes = path.read_bytes()
        mime_type = mimetypes.guess_type(path.name)[0] or "application/octet-stream"
        boundary = f"----EeumUpload{uuid.uuid4().hex}"
        body = _encode_multipart(boundary, {}, [("file", path.name, mime_type, raw_bytes)])
        upload_url = f"{GATEWAY_URL}/media/moai-artifacts/v1/artifacts/v1/{urllib.parse.quote(file_id, safe='')}"
        req = urllib.request.Request(
            upload_url,
            data=body,
            headers={
                "User-Agent": USER_AGENT,
                "Origin": self.base_url,
                "Referer": f"{self.base_url}/",
                "Authorization": f"Bearer {gw_ticket}",
                "X-Artifact-Token": token,
                "Content-Type": f"multipart/form-data; boundary={boundary}",
                "Content-Length": str(len(body)),
            },
            method="POST",
        )
        try:
            with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                raw = resp.read().decode("utf-8", errors="replace").strip()
                res_obj = json.loads(raw) if raw else {}
        except urllib.error.HTTPError as exc:
            try:
                err = exc.read().decode("utf-8", errors="replace")
                raise EeumAPIError(f"파일 업로드 실패 (HTTP {exc.code}): {err[:200]}", status=exc.code) from exc
            finally:
                try:
                    exc.close()
                except Exception:
                    pass
        return {"file_id": file_id, "file_name": path.name, "size": len(raw_bytes), "response": res_obj}
