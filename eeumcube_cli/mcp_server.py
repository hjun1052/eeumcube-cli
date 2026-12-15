"""Zero-dependency stdio MCP (Model Context Protocol) server for 이음큐브."""

from __future__ import annotations

import json
import os
import shutil
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from . import __version__
from .client import BASE_URL, EeumAPIError, EeumClient

MCP_PROTOCOL_VERSION = "2024-11-05"

MCP_TOOLS: List[Dict[str, Any]] = [
    {
        "name": "eeum_chat",
        "description": "Search, research, and summarize in Korean via Daum/Kakao EumCube (eeumcube.daum.net). Supports speed/balanced/quality modes with no login required.",
        "inputSchema": {
            "type": "object",
            "properties": {
                "prompt": {"type": "string", "description": "Question or research query"},
                "mode": {
                    "type": "string",
                    "enum": ["auto", "speed", "balanced", "quality"],
                    "description": "Optimization mode (default: auto)",
                },
                "thread_id": {"type": "string", "description": "Optional thread_id to continue conversation"},
            },
            "required": ["prompt"],
        },
    },
    {
        "name": "eeum_trend",
        "description": "Fetch live Korean realtime trending search keywords from Daum/EumCube (no login required).",
        "inputSchema": {"type": "object", "properties": {}},
    },
    {
        "name": "eeum_tts",
        "description": "Synthesize Korean speech MP3 using EumCube's NC Varco TTS (voices: mina, marceline, leila, lucas, mathias; no login required).",
        "inputSchema": {
            "type": "object",
            "properties": {
                "text": {"type": "string", "description": "Korean text to synthesize"},
                "output_path": {"type": "string", "description": "File path to save the output .mp3"},
                "voice": {
                    "type": "string",
                    "enum": ["mina", "marceline", "leila", "lucas", "mathias"],
                    "description": "Voice preset (default: mina)",
                },
                "speed": {"type": "number", "description": "Playback speed (default: 1.0)"},
            },
            "required": ["text", "output_path"],
        },
    },
    {
        "name": "eeum_list_threads",
        "description": "List recent EumCube conversation threads.",
        "inputSchema": {
            "type": "object",
            "properties": {"limit": {"type": "integer", "description": "Max items (default: 20)"}},
        },
    },
]


def _ok(req_id: Any, result: Any) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "result": result}


def _err(req_id: Any, code: int, message: str) -> Dict[str, Any]:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


class EeumMCPServer:
    def __init__(self, client: Optional[EeumClient] = None, base_url: str = BASE_URL) -> None:
        self.client = client or EeumClient(base_url=base_url)

    def handle_message(self, msg: Dict[str, Any]) -> Optional[Dict[str, Any]]:
        req_id = msg.get("id")
        method = str(msg.get("method") or "")
        params = msg.get("params") if isinstance(msg.get("params"), dict) else {}

        if req_id is None and method.startswith("notifications/"):
            return None
        if method == "initialize":
            return _ok(
                req_id,
                {
                    "protocolVersion": MCP_PROTOCOL_VERSION,
                    "capabilities": {"tools": {}},
                    "serverInfo": {"name": "eeumcube-cli", "version": __version__},
                },
            )
        if method == "ping":
            return _ok(req_id, {})
        if method == "tools/list":
            return _ok(req_id, {"tools": MCP_TOOLS})
        if method == "tools/call":
            name = str(params.get("name") or "")
            args = params.get("arguments") if isinstance(params.get("arguments"), dict) else {}
            try:
                out = self._dispatch(name, args)
                return _ok(req_id, {"content": [{"type": "text", "text": out}], "isError": False})
            except (EeumAPIError, ValueError) as exc:
                return _ok(req_id, {"content": [{"type": "text", "text": f"Error: {exc}"}], "isError": True})
            except Exception as exc:
                return _ok(req_id, {"content": [{"type": "text", "text": f"Internal error: {exc}"}], "isError": True})
        if req_id is None:
            return None
        return _err(req_id, -32601, f"Method not found: {method}")

    def _dispatch(self, name: str, args: Dict[str, Any]) -> str:
        if name == "eeum_chat":
            prompt = str(args.get("prompt") or "").strip()
            if not prompt:
                raise ValueError("'prompt' is required.")
            mode = str(args.get("mode") or "auto")
            tid = str(args.get("thread_id") or "").strip() or None
            res = self.client.chat(text=prompt, thread_id=tid, optimization_mode=mode)
            return json.dumps(
                {
                    "thread_id": res.thread_id,
                    "text": res.text,
                    "sources": res.sources,
                    "error": res.error,
                },
                ensure_ascii=False,
                indent=2,
            )
        if name == "eeum_trend":
            return json.dumps(self.client.get_trends(), ensure_ascii=False, indent=2)
        if name == "eeum_tts":
            text = str(args.get("text") or "").strip()
            out_path = str(args.get("output_path") or "").strip()
            if not text or not out_path:
                raise ValueError("'text' and 'output_path' are required.")
            voice = str(args.get("voice") or "mina")
            speed = float(args.get("speed") or 1.0)
            saved = self.client.text_to_speech(text, Path(out_path), voice=voice, speed=speed)
            return json.dumps({"saved_path": str(saved), "voice": voice, "speed": speed}, ensure_ascii=False, indent=2)
        if name == "eeum_list_threads":
            limit = int(args.get("limit") or 20)
            return json.dumps(self.client.list_threads(limit=limit), ensure_ascii=False, indent=2)
        raise ValueError(f"Unknown tool: {name}")

    def serve_stdio(self, in_stream: Any = None, out_stream: Any = None) -> int:
        reader = in_stream or sys.stdin
        writer = out_stream or sys.stdout
        if in_stream is None and hasattr(sys.stdin, "isatty") and sys.stdin.isatty():
            print(
                "eeumcube-cli MCP 서버 (stdio)가 JSON-RPC 입력을 대기 중입니다. (종료: Ctrl+C)",
                file=sys.stderr,
                flush=True,
            )
        try:
            for raw in reader:
                line = raw.strip()
                if not line:
                    continue
                try:
                    msg = json.loads(line)
                except json.JSONDecodeError as exc:
                    writer.write(json.dumps(_err(None, -32700, f"Parse error: {exc}")) + "\n")
                    writer.flush()
                    continue
                if isinstance(msg, dict):
                    resp = self.handle_message(msg)
                    if resp is not None:
                        writer.write(json.dumps(resp, ensure_ascii=False) + "\n")
                        writer.flush()
        except KeyboardInterrupt:
            pass
        return 0


# ------------------------------------------------------------------
# One-click MCP client registration (Claude Desktop, Cursor, Claude Code, Antigravity)
# ------------------------------------------------------------------

def _mcp_client_paths() -> Dict[str, Tuple[str, Path]]:
    home = Path.home()
    if sys.platform == "darwin":
        claude_cfg = home / "Library" / "Application Support" / "Claude" / "claude_desktop_config.json"
    elif os.name == "nt":
        appdata = Path(os.environ.get("APPDATA") or (home / "AppData" / "Roaming"))
        claude_cfg = appdata / "Claude" / "claude_desktop_config.json"
    else:
        claude_cfg = home / ".config" / "Claude" / "claude_desktop_config.json"
    return {
        "claude-desktop": ("Claude Desktop", claude_cfg),
        "cursor": ("Cursor", home / ".cursor" / "mcp.json"),
        "claude-code": ("Claude Code", home / ".claude.json"),
        "antigravity": ("Antigravity", home / ".gemini" / "antigravity" / "mcp_config.json"),
    }


def _resolve_eeum_command() -> Tuple[str, List[str]]:
    found = shutil.which("eeum")
    if found:
        return found, ["mcp"]
    return sys.executable, ["-m", "eeumcube_cli", "mcp"]


def install_mcp_clients(targets: Optional[List[str]] = None) -> List[Tuple[str, str, str]]:
    """Register `eeumcube` MCP server into detected or specified JSON-based MCP clients."""
    clients = _mcp_client_paths()
    cmd, args = _resolve_eeum_command()
    selected = targets or [k for k, (_, p) in clients.items() if p.exists() or p.parent.exists()]
    results: List[Tuple[str, str, str]] = []
    for key in selected:
        if key not in clients:
            results.append((key, "skipped", "지원하지 않는 클라이언트"))
            continue
        label, path = clients[key]
        try:
            data = json.loads(path.read_text(encoding="utf-8")) if path.is_file() else {}
            if not isinstance(data, dict):
                data = {}
            servers = data.setdefault("mcpServers", {})
            if not isinstance(servers, dict):
                servers = {}
                data["mcpServers"] = servers
            servers["eeumcube"] = {"command": cmd, "args": args}
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            results.append((label, "installed", str(path)))
        except Exception as exc:
            results.append((label, "error", str(exc)))
    return results


def uninstall_mcp_clients(targets: Optional[List[str]] = None) -> List[Tuple[str, str, str]]:
    clients = _mcp_client_paths()
    selected = targets or list(clients.keys())
    results: List[Tuple[str, str, str]] = []
    for key in selected:
        if key not in clients:
            continue
        label, path = clients[key]
        if not path.is_file():
            continue
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("mcpServers"), dict) and "eeumcube" in data["mcpServers"]:
                del data["mcpServers"]["eeumcube"]
                path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
                results.append((label, "removed", str(path)))
        except Exception as exc:
            results.append((label, "error", str(exc)))
    return results


def mcp_clients_status() -> List[Tuple[str, bool, str]]:
    out: List[Tuple[str, bool, str]] = []
    for _, (label, path) in _mcp_client_paths().items():
        registered = False
        if path.is_file():
            try:
                data = json.loads(path.read_text(encoding="utf-8"))
                registered = isinstance(data, dict) and isinstance(data.get("mcpServers"), dict) and "eeumcube" in data["mcpServers"]
            except Exception:
                pass
        out.append((label, registered, str(path)))
    return out

