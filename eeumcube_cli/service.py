"""Cross-platform background daemon management for `eeum serve` (launchd / systemd / schtasks)."""

from __future__ import annotations

import os
import plistlib
import shutil
import subprocess
import sys
from pathlib import Path
from typing import Any, Dict, Optional

from .client import get_default_config_dir

SERVICE_LABEL = "com.eeumcube-cli.serve"
SYSTEMD_UNIT = "eeumcube-serve.service"
WIN_TASK_NAME = "EeumcubeCliServe"

LOG_DIR = get_default_config_dir() / "logs"
STDOUT_LOG = LOG_DIR / "serve.log"
STDERR_LOG = LOG_DIR / "serve.stderr.log"


def _launchd_plist_path() -> Path:
    return Path.home() / "Library" / "LaunchAgents" / f"{SERVICE_LABEL}.plist"


def _systemd_unit_path() -> Path:
    return Path.home() / ".config" / "systemd" / "user" / SYSTEMD_UNIT


def _build_command(eeum_bin: Path, host: str, port: int, api_key: Optional[str]) -> list:
    if eeum_bin.is_file():
        cmd = [sys.executable, str(eeum_bin), "serve", "--host", host, "--port", str(port)]
    else:
        cmd = [sys.executable, "-m", "eeumcube_cli", "serve", "--host", host, "--port", str(port)]
    if api_key:
        cmd.extend(["--api-key", api_key])
    return cmd


def install_service(
    eeum_bin: Path,
    host: str = "127.0.0.1",
    port: int = 8788,
    api_key: Optional[str] = None,
) -> Path:
    LOG_DIR.mkdir(parents=True, exist_ok=True)
    cmd = _build_command(eeum_bin, host, port, api_key)

    if sys.platform == "darwin":
        plist_path = _launchd_plist_path()
        plist_path.parent.mkdir(parents=True, exist_ok=True)
        plist = {
            "Label": SERVICE_LABEL,
            "ProgramArguments": cmd,
            "RunAtLoad": True,
            "KeepAlive": True,
            "StandardOutPath": str(STDOUT_LOG),
            "StandardErrorPath": str(STDERR_LOG),
            "EnvironmentVariables": {
                "PATH": os.environ.get("PATH", "/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin"),
                "PYTHONUNBUFFERED": "1",
            },
        }
        with plist_path.open("wb") as fh:
            plistlib.dump(plist, fh)
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", domain, str(plist_path)], check=False, capture_output=True)
        res = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"launchctl bootstrap 실패: {res.stderr.strip() or res.stdout.strip()}")
        return plist_path

    if sys.platform.startswith("linux"):
        unit_path = _systemd_unit_path()
        unit_path.parent.mkdir(parents=True, exist_ok=True)
        exec_line = " ".join(f'"{x}"' if " " in x else x for x in cmd)
        unit_text = (
            "[Unit]\nDescription=eeumcube-cli OpenAI-compatible server\nAfter=network-online.target\n\n"
            "[Service]\nType=simple\n"
            f"ExecStart={exec_line}\n"
            "Restart=on-failure\nRestartSec=3\n"
            f"StandardOutput=append:{STDOUT_LOG}\nStandardError=append:{STDERR_LOG}\n\n"
            "[Install]\nWantedBy=default.target\n"
        )
        unit_path.write_text(unit_text, encoding="utf-8")
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        res = subprocess.run(["systemctl", "--user", "enable", "--now", SYSTEMD_UNIT], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"systemctl enable 실패: {res.stderr.strip()}")
        return unit_path

    if os.name == "nt":
        exec_str = " ".join(f'"{x}"' for x in cmd)
        res = subprocess.run(
            ["schtasks", "/Create", "/F", "/SC", "ONLOGON", "/TN", WIN_TASK_NAME, "/TR", exec_str],
            capture_output=True,
            text=True,
        )
        if res.returncode != 0:
            raise RuntimeError(f"schtasks 등록 실패: {res.stderr.strip() or res.stdout.strip()}")
        subprocess.run(["schtasks", "/Run", "/TN", WIN_TASK_NAME], check=False)
        return Path(WIN_TASK_NAME)

    raise RuntimeError(f"지원하지 않는 플랫폼입니다: {sys.platform}")


def start_service() -> None:
    if sys.platform == "darwin":
        plist_path = _launchd_plist_path()
        if not plist_path.is_file():
            raise RuntimeError("서비스가 등록되지 않았습니다 (`eeum service install` 먼저 실행).")
        domain = f"gui/{os.getuid()}"
        target = f"{domain}/{SERVICE_LABEL}"
        res = subprocess.run(["launchctl", "kickstart", "-k", target], capture_output=True, text=True)
        if res.returncode != 0:
            res2 = subprocess.run(["launchctl", "bootstrap", domain, str(plist_path)], capture_output=True, text=True)
            if res2.returncode != 0:
                raise RuntimeError(f"서비스 시작 실패: {res2.stderr.strip() or res.stderr.strip()}")
        return
    if sys.platform.startswith("linux"):
        res = subprocess.run(["systemctl", "--user", "restart", SYSTEMD_UNIT], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"서비스 시작 실패: {res.stderr.strip()}")
        return
    if os.name == "nt":
        res = subprocess.run(["schtasks", "/Run", "/TN", WIN_TASK_NAME], capture_output=True, text=True)
        if res.returncode != 0:
            raise RuntimeError(f"서비스 시작 실패: {res.stderr.strip() or res.stdout.strip()}")
        return
    raise RuntimeError(f"지원하지 않는 플랫폼: {sys.platform}")


def stop_service() -> None:
    if sys.platform == "darwin":
        domain = f"gui/{os.getuid()}"
        subprocess.run(["launchctl", "bootout", domain, str(_launchd_plist_path())], check=False, capture_output=True)
        return
    if sys.platform.startswith("linux"):
        subprocess.run(["systemctl", "--user", "stop", SYSTEMD_UNIT], check=False)
        return
    if os.name == "nt":
        subprocess.run(["schtasks", "/End", "/TN", WIN_TASK_NAME], check=False)
        return


def uninstall_service() -> bool:
    stop_service()
    if sys.platform == "darwin":
        p = _launchd_plist_path()
        if p.exists():
            p.unlink()
            return True
        return False
    if sys.platform.startswith("linux"):
        subprocess.run(["systemctl", "--user", "disable", SYSTEMD_UNIT], check=False)
        p = _systemd_unit_path()
        if p.exists():
            p.unlink()
            subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
            return True
        return False
    if os.name == "nt":
        res = subprocess.run(["schtasks", "/Delete", "/F", "/TN", WIN_TASK_NAME], capture_output=True, text=True)
        return res.returncode == 0
    return False


def service_status() -> Dict[str, Any]:
    if sys.platform == "darwin":
        p = _launchd_plist_path()
        installed = p.is_file()
        running = False
        pid: Optional[int] = None
        if installed:
            res = subprocess.run(["launchctl", "print", f"gui/{os.getuid()}/{SERVICE_LABEL}"], capture_output=True, text=True)
            if res.returncode == 0:
                for ln in res.stdout.splitlines():
                    s = ln.strip()
                    if s.startswith("pid = "):
                        try:
                            pid = int(s.split("=", 1)[1].strip())
                            running = pid > 0
                        except ValueError:
                            pass
        return {
            "backend": "macOS launchd",
            "label": SERVICE_LABEL,
            "installed": installed,
            "running": running,
            "pid": pid,
            "config_path": str(p),
            "stdout_log": str(STDOUT_LOG),
        }
    if sys.platform.startswith("linux"):
        p = _systemd_unit_path()
        installed = p.is_file()
        running = False
        if installed and shutil.which("systemctl"):
            res = subprocess.run(["systemctl", "--user", "is-active", SYSTEMD_UNIT], capture_output=True, text=True)
            running = res.stdout.strip() == "active"
        return {
            "backend": "Linux systemd --user",
            "label": SYSTEMD_UNIT,
            "installed": installed,
            "running": running,
            "pid": None,
            "config_path": str(p),
            "stdout_log": str(STDOUT_LOG),
        }
    if os.name == "nt":
        installed = False
        running = False
        res = subprocess.run(
            ["schtasks", "/Query", "/TN", WIN_TASK_NAME, "/FO", "LIST"],
            capture_output=True,
            text=True,
        )
        if res.returncode == 0:
            installed = True
            running = "Running" in res.stdout or "실행 중" in res.stdout
        return {
            "backend": "Windows Task Scheduler",
            "label": WIN_TASK_NAME,
            "installed": installed,
            "running": running,
            "pid": None,
            "config_path": WIN_TASK_NAME,
            "stdout_log": str(STDOUT_LOG),
        }
    return {
        "backend": sys.platform,
        "label": WIN_TASK_NAME,
        "installed": False,
        "running": False,
        "pid": None,
        "config_path": WIN_TASK_NAME,
        "stdout_log": str(STDOUT_LOG),
    }
