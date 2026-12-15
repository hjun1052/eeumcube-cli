"""Unit tests for eeumcube-cli (client, OpenAI server Chat + TTS, MCP server, CLI)."""

from __future__ import annotations

import io
import json
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from unittest import mock

from eeumcube_cli.client import (
    EeumChatResult,
    EeumClient,
    _extract_retry_delay,
    _extract_text_from_aurora_patches,
    _split_utf8_chunks,
    extract_cookie_from_curl,
)
from eeumcube_cli.mcp_server import EeumMCPServer, install_mcp_clients, mcp_clients_status, uninstall_mcp_clients
from eeumcube_cli.server import EeumOpenAIServer, build_prompt_from_messages


class TestClientHelpers(unittest.TestCase):
    def test_split_utf8_chunks_respects_byte_limit(self) -> None:
        text = "안녕하세요. " * 200
        chunks = _split_utf8_chunks(text, max_bytes=300)
        self.assertGreater(len(chunks), 1)
        for ch in chunks:
            self.assertLessEqual(len(ch.encode("utf-8")), 300)

    def test_extract_cookie_from_curl(self) -> None:
        raw = "curl 'https://eeumcube.daum.net/moai?w=ai' -H 'cookie: __Host-ai_sid=abc; uvkey=123'"
        self.assertEqual(extract_cookie_from_curl(raw), "__Host-ai_sid=abc; uvkey=123")

    def test_extract_aurora_patches(self) -> None:
        patches = [
            {"op": "append", "path": "/body/markdown", "value": "서울 날씨는 "},
            {"op": "append", "path": "/body/markdown", "value": "맑음입니다."},
            {"title": "기상청", "url": "https://weather.go.kr"},
        ]
        txt, srcs = _extract_text_from_aurora_patches(patches)
        self.assertEqual(txt, "서울 날씨는 맑음입니다.")
        self.assertEqual(len(srcs), 1)
        self.assertEqual(srcs[0]["url"], "https://weather.go.kr")

    def test_voice_resolution_and_aliases(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            c = EeumClient(config_dir=Path(td))
            self.assertEqual(c.resolve_voice_uuid("mina"), c.resolve_voice_uuid("alloy"))
            self.assertEqual(c.resolve_voice_uuid("lucas"), c.resolve_voice_uuid("echo"))
            self.assertNotEqual(c.resolve_voice_uuid("mina"), c.resolve_voice_uuid("lucas"))

    def test_extract_retry_delay_from_json_capacity_error(self) -> None:
        fake_exc = mock.MagicMock()
        fake_exc.headers = {}
        delay = _extract_retry_delay(fake_exc, '{"code":"upstream_at_capacity","retry_after_sec":5}', 0)
        self.assertEqual(delay, 5.0)


class TestOpenAIServerAndMCP(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = mock.MagicMock(spec=EeumClient)
        self.fake.chat.return_value = EeumChatResult(
            thread_id="th-1",
            item_id="item-1",
            text="서울은 맑습니다.",
            sources=[{"title": "기상청", "url": "https://weather.go.kr"}],
            status="completed",
        )
        self.fake.get_trends.return_value = {
            "updated_at": "2026-12-15T10:00:00+09:00",
            "keywords": [{"rank": 1, "keyword": "모두의 AI", "status": "new"}],
        }
        self.fake.text_to_speech_bytes.return_value = b"ID3\x04FAKE_MP3_BYTES"
        self.fake.list_threads.return_value = {"items": [{"id": "th-1", "title": "날씨"}]}

        self.server = EeumOpenAIServer(("127.0.0.1", 0), api_key="secret", client_factory=lambda: self.fake)
        self.port = self.server.server_address[1]
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()

    def _url(self, p: str) -> str:
        return f"http://127.0.0.1:{self.port}{p}"

    def test_health_auth_and_models(self) -> None:
        with urllib.request.urlopen(self._url("/health")) as r:
            self.assertEqual(r.status, 200)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self._url("/v1/models"))
        self.assertEqual(ctx.exception.code, 401)
        ctx.exception.close()

        req = urllib.request.Request(self._url("/v1/models"), headers={"Authorization": "Bearer secret"})
        with urllib.request.urlopen(req) as r:
            ids = [m["id"] for m in json.loads(r.read())["data"]]
            self.assertIn("eeumcube", ids)
            self.assertIn("tts-1", ids)

    def test_chat_completions_non_streaming_and_streaming(self) -> None:
        req = urllib.request.Request(
            self._url("/v1/chat/completions"),
            data=json.dumps(
                {"model": "eeumcube", "reasoning_effort": "high", "messages": [{"role": "user", "content": "서울 날씨"}]}
            ).encode("utf-8"),
            headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            data = json.loads(r.read())
            self.assertIn("서울은 맑습니다.", data["choices"][0]["message"]["content"])
            self.assertEqual(r.headers.get("X-Eeum-Thread-Id"), "th-1")
            self.assertEqual(self.fake.chat.call_args.kwargs.get("optimization_mode"), "quality")

        # Streaming
        def fake_stream(text, on_delta=None, **kwargs):
            if on_delta:
                on_delta("안녕 ")
                on_delta("이음큐브")
            return EeumChatResult(thread_id="th-2", text="안녕 이음큐브", status="completed")

        self.fake.chat.side_effect = fake_stream
        req2 = urllib.request.Request(
            self._url("/v1/chat/completions"),
            data=json.dumps(
                {
                    "model": "eeumcube",
                    "messages": [{"role": "user", "content": "안녕"}],
                    "stream": True,
                    "stream_options": {"include_usage": True},
                }
            ).encode("utf-8"),
            headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req2) as r2:
            raw = r2.read().decode("utf-8")
            self.assertIn("안녕 ", raw)
            self.assertIn('"usage"', raw)
            self.assertIn("[DONE]", raw)

    def test_openai_audio_speech_tts_and_trends(self) -> None:
        req = urllib.request.Request(
            self._url("/v1/audio/speech"),
            data=json.dumps({"model": "tts-1", "input": "테스트 음성", "voice": "alloy", "speed": 1.1}).encode("utf-8"),
            headers={"Authorization": "Bearer secret", "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as r:
            self.assertEqual(r.headers.get("Content-Type"), "audio/mpeg")
            self.assertEqual(r.read(), b"ID3\x04FAKE_MP3_BYTES")

        req_t = urllib.request.Request(self._url("/v1/trends"), headers={"Authorization": "Bearer secret"})
        with urllib.request.urlopen(req_t) as rt:
            td = json.loads(rt.read())
            self.assertEqual(td["keywords"][0]["keyword"], "모두의 AI")

    def test_mcp_server_tools(self) -> None:
        mcp = EeumMCPServer(client=self.fake)
        r_list = mcp.handle_message({"jsonrpc": "2.0", "id": 1, "method": "tools/list"})
        assert r_list is not None
        names = [t["name"] for t in r_list["result"]["tools"]]
        self.assertEqual(names, ["eeum_chat", "eeum_trend", "eeum_tts", "eeum_list_threads"])

        r_tr = mcp.handle_message(
            {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "eeum_trend", "arguments": {}}}
        )
        assert r_tr is not None
        self.assertFalse(r_tr["result"]["isError"])
        self.assertIn("모두의 AI", r_tr["result"]["content"][0]["text"])

    def test_build_prompt_from_messages(self) -> None:
        p = build_prompt_from_messages([{"role": "system", "content": "간결하게"}, {"role": "user", "content": "안녕"}])
        self.assertIn("[시스템 지침]", p)
        self.assertIn("안녕", p)

    def test_mcp_install_and_uninstall_isolated(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = Path(td) / "cursor_mcp.json"
            with mock.patch("eeumcube_cli.mcp_server._mcp_client_paths", return_value={"cursor": ("Cursor", cfg)}):
                res_in = install_mcp_clients(["cursor"])
                self.assertEqual(res_in[0][1], "installed")
                st1 = mcp_clients_status()
                self.assertTrue(st1[0][1])
                res_un = uninstall_mcp_clients(["cursor"])
                self.assertEqual(res_un[0][1], "removed")
                st2 = mcp_clients_status()
                self.assertFalse(st2[0][1])


if __name__ == "__main__":
    unittest.main()
