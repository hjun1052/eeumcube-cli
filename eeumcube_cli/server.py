"""Zero-dependency OpenAI-compatible HTTP proxy for 이음큐브 (/v1/chat/completions + /v1/audio/speech)."""

from __future__ import annotations

import hmac
import json
import os
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .client import BASE_URL, EeumAPIError, EeumClient

DEFAULT_HOST = "127.0.0.1"
DEFAULT_PORT = 8788
MAX_REQUEST_BODY_BYTES = 16 * 1024 * 1024

AVAILABLE_MODELS: List[Dict[str, Any]] = [
    {"id": "eeumcube", "object": "model", "owned_by": "daum-eeumcube"},
    {"id": "eeumcube-speed", "object": "model", "owned_by": "daum-eeumcube"},
    {"id": "eeumcube-balanced", "object": "model", "owned_by": "daum-eeumcube"},
    {"id": "eeumcube-quality", "object": "model", "owned_by": "daum-eeumcube"},
    {"id": "tts-1", "object": "model", "owned_by": "nc-varco-eeumcube"},
]

MODEL_TO_MODE: Dict[str, str] = {
    "eeumcube": "auto",
    "eeumcube-auto": "auto",
    "eeumcube-speed": "speed",
    "eeumcube-balanced": "balanced",
    "eeumcube-quality": "quality",
}

REASONING_EFFORT_TO_MODE: Dict[str, str] = {
    "minimal": "speed",
    "low": "speed",
    "medium": "balanced",
    "high": "quality",
    "xhigh": "quality",
}


def _extract_message_text(content: Any) -> str:
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: List[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") in ("text", "input_text") and item.get("text"):
                parts.append(str(item["text"]))
        return "\n".join(parts)
    return "" if content is None else str(content)


def build_prompt_from_messages(messages: List[Dict[str, Any]], has_thread: bool = False) -> str:
    norm: List[Tuple[str, str]] = []
    for m in messages:
        if not isinstance(m, dict):
            continue
        role = str(m.get("role") or "user").lower()
        txt = _extract_message_text(m.get("content")).strip()
        if txt:
            norm.append((role, txt))
    if not norm:
        return ""
    if has_thread:
        for role, txt in reversed(norm):
            if role == "user":
                return txt
        return norm[-1][1]
    sys_parts = [t for r, t in norm if r in ("system", "developer")]
    conv = [(r, t) for r, t in norm if r not in ("system", "developer")]
    if not sys_parts and len(conv) == 1 and conv[0][0] == "user":
        return conv[0][1]
    sections: List[str] = []
    if sys_parts:
        sections.append("[시스템 지침]\n" + "\n\n".join(sys_parts))
    if len(conv) == 1:
        sections.append(conv[0][1])
    elif conv:
        hist = [f"{'사용자' if r == 'user' else '어시스턴트'}: {t}" for r, t in conv[:-1]]
        sections.append("[이전 대화]\n" + "\n".join(hist))
        sections.append("[현재 질문]\n" + conv[-1][1])
    return "\n\n".join(sections)


class EeumOpenAIServer(ThreadingHTTPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(
        self,
        server_address: Tuple[str, int],
        base_url: str = BASE_URL,
        config_dir: Optional[Path] = None,
        api_key: Optional[str] = None,
        client_factory: Optional[Any] = None,
    ) -> None:
        super().__init__(server_address, EeumOpenAIHandler)
        self.eeum_base_url = base_url
        self.eeum_config_dir = config_dir
        self.api_key = api_key
        self._client_factory = client_factory
        self._shared_client: Optional[EeumClient] = (
            None if client_factory is not None else EeumClient(base_url=base_url, config_dir=config_dir)
        )
        self._sessions_lock = threading.Lock()
        self._sessions: Dict[str, Tuple[str, int]] = {}

    def make_client(self) -> EeumClient:
        if self._client_factory is not None:
            return self._client_factory()
        assert self._shared_client is not None
        return self._shared_client


class EeumOpenAIHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        ts = time.strftime("%H:%M:%S")
        print(f"[{ts}] {self.address_string()} {format % args}", flush=True)

    def _cors(self) -> None:
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, HEAD, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Authorization, Content-Type, X-Eeum-Thread-Id")
        self.send_header("Access-Control-Expose-Headers", "X-Eeum-Thread-Id")

    def _send_json(self, status: int, payload: Any, extra_headers: Optional[Dict[str, str]] = None) -> None:
        raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self._cors()
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def _send_error_json(self, status: int, message: str, err_type: str = "api_error") -> None:
        self._send_json(status, {"error": {"message": message, "type": err_type}})

    def _check_auth(self) -> bool:
        srv: EeumOpenAIServer = self.server  # type: ignore[assignment]
        if not srv.api_key:
            return True
        auth = self.headers.get("Authorization") or ""
        if not hmac.compare_digest(auth, f"Bearer {srv.api_key}"):
            self._send_error_json(401, "Invalid API key.", "invalid_request_error")
            return False
        return True

    def _read_json(self) -> Optional[Dict[str, Any]]:
        try:
            length = int(self.headers.get("Content-Length") or "0")
        except ValueError:
            self._send_error_json(400, "Invalid Content-Length.", "invalid_request_error")
            return None
        if length < 0 or length > MAX_REQUEST_BODY_BYTES:
            self._send_error_json(413, "Request body too large.", "invalid_request_error")
            return None
        raw = self.rfile.read(length) if length > 0 else b""
        try:
            obj = json.loads(raw.decode("utf-8"))
        except Exception as exc:
            self._send_error_json(400, f"Invalid JSON: {exc}", "invalid_request_error")
            return None
        if not isinstance(obj, dict):
            self._send_error_json(400, "Body must be a JSON object.", "invalid_request_error")
            return None
        return obj

    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_HEAD(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        self.send_response(200 if path in ("/health", "/v1/models") else 404)
        self._cors()
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        if path in ("/", "/health"):
            self._send_json(200, {"status": "ok", "service": "eeumcube-cli", "version": __version__})
            return
        if not self._check_auth():
            return
        if path in ("/v1/models", "/models"):
            now = int(time.time())
            self._send_json(200, {"object": "list", "data": [{**m, "created": now} for m in AVAILABLE_MODELS]})
            return
        if path in ("/v1/trends", "/trends"):
            srv: EeumOpenAIServer = self.server  # type: ignore[assignment]
            try:
                self._send_json(200, srv.make_client().get_trends())
            except EeumAPIError as exc:
                self._send_error_json(exc.status or 502, str(exc))
            return
        self._send_error_json(404, f"Unknown endpoint: {path}", "invalid_request_error")

    def do_POST(self) -> None:
        if not self._check_auth():
            return
        path = self.path.split("?", 1)[0].rstrip("/") or "/"
        body = self._read_json()
        if body is None:
            return
        srv: EeumOpenAIServer = self.server  # type: ignore[assignment]

        if path in ("/v1/audio/speech", "/audio/speech"):
            text = str(body.get("input") or "").strip()
            if not text:
                self._send_error_json(400, "'input' is required.", "invalid_request_error")
                return
            voice = str(body.get("voice") or "mina")
            speed = float(body.get("speed") or 1.0)
            try:
                mp3 = srv.make_client().text_to_speech_bytes(text, voice=voice, speed=speed)
            except EeumAPIError as exc:
                self._send_error_json(exc.status or 502, str(exc))
                return
            self.send_response(200)
            self._cors()
            self.send_header("Content-Type", "audio/mpeg")
            self.send_header("Content-Length", str(len(mp3)))
            self.end_headers()
            self.wfile.write(mp3)
            return

        if path not in ("/v1/chat/completions", "/chat/completions"):
            self._send_error_json(404, f"Unknown endpoint: {path}", "invalid_request_error")
            return

        messages = body.get("messages")
        if not isinstance(messages, list) or not messages:
            self._send_error_json(400, "'messages' must be a non-empty array.", "invalid_request_error")
            return

        req_model = str(body.get("model") or "eeumcube")
        mode = MODEL_TO_MODE.get(req_model.strip().lower(), "auto")
        effort = str(body.get("reasoning_effort") or "").strip().lower()
        if mode == "auto" and effort in REASONING_EFFORT_TO_MODE:
            mode = REASONING_EFFORT_TO_MODE[effort]
        stream = bool(body.get("stream", False))
        stream_opts = body.get("stream_options") if isinstance(body.get("stream_options"), dict) else {}
        include_usage = bool(stream_opts.get("include_usage", False))
        explicit_tid = (
            body.get("thread_id")
            or body.get("conversation_id")
            or self.headers.get("X-Eeum-Thread-Id")
        )
        session_key = str(body.get("user") or "").strip()
        tid: Optional[str] = str(explicit_tid) if explicit_tid else None
        turn = 1
        if not tid and session_key and len(messages) > 1:
            with srv._sessions_lock:
                if session_key in srv._sessions:
                    tid, prev_turn = srv._sessions[session_key]
                    turn = prev_turn + 1

        prompt = build_prompt_from_messages(messages, has_thread=bool(tid))
        if not prompt:
            self._send_error_json(400, "No prompt content found.", "invalid_request_error")
            return

        client = srv.make_client()
        cid = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())

        if not stream:
            try:
                res = client.chat(text=prompt, thread_id=tid, turn=turn, optimization_mode=mode)
            except EeumAPIError as exc:
                self._send_error_json(exc.status or 502, str(exc))
                return
            if session_key and res.thread_id:
                with srv._sessions_lock:
                    srv._sessions[session_key] = (res.thread_id, turn)
            content = res.text or res.error or ""
            if res.sources:
                src_lines = "\n".join(f"- [{s['title']}]({s['url']})" for s in res.sources[:5])
                content = f"{content}\n\n[참고 출처]\n{src_lines}" if content else src_lines
            pt = max(1, len(prompt) // 3)
            ct = max(1, len(content) // 3)
            self._send_json(
                200,
                {
                    "id": cid,
                    "object": "chat.completion",
                    "created": created,
                    "model": req_model,
                    "choices": [
                        {
                            "index": 0,
                            "message": {"role": "assistant", "content": content},
                            "finish_reason": "stop",
                        }
                    ],
                    "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
                },
                extra_headers={"X-Eeum-Thread-Id": res.thread_id} if res.thread_id else None,
            )
            return

        # Streaming SSE (RFC 9112 chunked)
        self.send_response(200)
        self._cors()
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache")
        self.send_header("Transfer-Encoding", "chunked")
        self.end_headers()

        def write_sse(obj: Any) -> None:
            line = f"data: {obj}\n\n" if isinstance(obj, str) else f"data: {json.dumps(obj, ensure_ascii=False)}\n\n"
            raw = line.encode("utf-8")
            self.wfile.write(f"{len(raw):x}\r\n".encode("ascii") + raw + b"\r\n")
            self.wfile.flush()

        write_sse(
            {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": req_model,
                "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
            }
        )

        streamed_chars = 0

        def on_delta(chunk: str) -> None:
            nonlocal streamed_chars
            streamed_chars += len(chunk)
            write_sse(
                {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": req_model,
                    "choices": [{"index": 0, "delta": {"content": chunk}, "finish_reason": None}],
                }
            )

        try:
            res = client.chat(text=prompt, thread_id=tid, turn=turn, optimization_mode=mode, on_delta=on_delta)
            if session_key and res.thread_id:
                with srv._sessions_lock:
                    srv._sessions[session_key] = (res.thread_id, turn)
            if res.error and not res.text:
                on_delta(res.error)
        except Exception as exc:
            on_delta(f"[오류] {exc}")

        write_sse(
            {
                "id": cid,
                "object": "chat.completion.chunk",
                "created": created,
                "model": req_model,
                "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
            }
        )
        if include_usage:
            pt = max(1, len(prompt) // 3)
            ct = max(1, streamed_chars // 3)
            write_sse(
                {
                    "id": cid,
                    "object": "chat.completion.chunk",
                    "created": created,
                    "model": req_model,
                    "choices": [],
                    "usage": {"prompt_tokens": pt, "completion_tokens": ct, "total_tokens": pt + ct},
                }
            )
        write_sse("[DONE]")
        self.wfile.write(b"0\r\n\r\n")
        self.wfile.flush()


def run_server(
    host: str = DEFAULT_HOST,
    port: int = DEFAULT_PORT,
    base_url: str = BASE_URL,
    api_key: Optional[str] = None,
) -> int:
    key = api_key if api_key is not None else (os.environ.get("EEUM_API_KEY") or None)
    srv = EeumOpenAIServer((host, port), base_url=base_url, api_key=key)
    print(f"eeumcube-cli OpenAI 호환 서버 실행 중: http://{host}:{port}/v1", flush=True)
    print(f"  - Chat   : POST http://{host}:{port}/v1/chat/completions", flush=True)
    print(f"  - TTS    : POST http://{host}:{port}/v1/audio/speech (NC Varco 한국어 무료 TTS)", flush=True)
    print(f"  - Trends : GET  http://{host}:{port}/v1/trends", flush=True)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\n서버를 종료합니다.", flush=True)
    finally:
        srv.server_close()
    return 0
