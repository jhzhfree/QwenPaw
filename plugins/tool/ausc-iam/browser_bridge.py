# -*- coding: utf-8 -*-
"""Browser presentation bridge for the ausc-iam plugin.

Two modes, selected explicitly or auto-detected:

* ``desktop`` - the server has a visible browser (DISPLAY/WAYLAND or a real
  Chrome/Chromium binary). The URL is opened with ``webbrowser.open`` so the
  user sees it on the server desktop and can keep operating it.
* ``vnc`` - the server is headless (this machine's current state). A virtual
  display (Xvfb) + headed Chromium + x11vnc + noVNC are started on demand and
  kept alive; the URL is navigated through CDP (never placed on the command
  line or on disk), and a noVNC HTTP link is returned so the user can see and
  operate the very same browser from their own machine.

Security: one-time URLs (e.g. ``open_secure_web``) are only handed to the
browser session; they are never written to logs, state files or the tool
result text.
"""

from __future__ import annotations

import asyncio
import json
import os
import re
import shutil
import signal
import socket
import sys
from pathlib import Path
from typing import Any

_STATE_DIR = Path.home() / ".ausc-browser"
_STATE_FILE = _STATE_DIR / "state.json"
_PROFILE_DIR = _STATE_DIR / "profile"
_LOG_DIR = _STATE_DIR / "logs"
_DEFAULT_DISPLAY = ":99"
_DEFAULT_CDP_PORT = 9222
_DEFAULT_VNC_PORT = 5900
_DEFAULT_NOVNC_PORT = 6080
_PROCESS_NAMES = ("xvfb", "x11vnc", "websockify", "chrome", "chromium")
_URL_RE = re.compile(r"https?://[^\s\"'<>]+")

# noVNC web root candidates on Debian/Ubuntu and Playwright/pip installs.
_NOVNC_WEB_CANDIDATES = (
    "/usr/share/novnc",
    "/usr/share/noVNC",
    "/opt/novnc",
)


def _which(name: str) -> str | None:
    return shutil.which(name)


def _has_display() -> bool:
    return bool(os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"))


def _playwright_chromium() -> str | None:
    """Locate a Playwright-managed Chromium binary, if downloaded."""
    configured = os.environ.get("PLAYWRIGHT_CHROMIUM_EXECUTABLE_PATH")
    if configured and Path(configured).is_file():
        return configured
    for base in (
        Path.home() / ".cache" / "ms-playwright",
        Path(os.environ.get("XDG_CACHE_HOME", str(Path.home() / ".cache")))
        / "ms-playwright",
    ):
        if not base.is_dir():
            continue
        for chrome in sorted(base.glob("chromium-*/chrome-linux/chrome")):
            if chrome.is_file() and os.access(chrome, os.X_OK):
                return str(chrome)
        for chrome in sorted(
            base.glob("chromium_headless_shell-*/chrome-linux/headless_shell"),
        ):
            if chrome.is_file() and os.access(chrome, os.X_OK):
                return str(chrome)
    return None


def _system_chromium() -> str | None:
    for name in (
        "google-chrome",
        "google-chrome-stable",
        "chromium",
        "chromium-browser",
        "microsoft-edge",
    ):
        found = _which(name)
        if found:
            return found
    for path in ("/usr/bin/chromium", "/usr/lib/chromium/chromium"):
        if Path(path).is_file():
            return path
    return None


def _browser_binary() -> str | None:
    return _system_chromium() or _playwright_chromium()


def _novnc_web_root() -> str | None:
    configured = os.environ.get("AUSC_NOVNC_WEB_ROOT")
    if configured and (Path(configured) / "vnc.html").is_file():
        return configured
    for path in _NOVNC_WEB_CANDIDATES:
        if (Path(path) / "vnc.html").is_file() or (
            Path(path) / "index.html"
        ).is_file():
            return path
    return None


def _load_state() -> dict[str, Any]:
    try:
        data = json.loads(_STATE_FILE.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, json.JSONDecodeError):
        return {}


def _save_state(state: dict[str, Any]) -> None:
    _STATE_DIR.mkdir(parents=True, exist_ok=True)
    _STATE_FILE.write_text(json.dumps(state, indent=2), encoding="utf-8")


def _pid_alive(pid: Any) -> bool:
    try:
        os.kill(int(pid), 0)
        return True
    except (TypeError, ValueError, ProcessLookupError):
        return False
    except PermissionError:
        return True


def _port_open(port: Any, host: str = "127.0.0.1") -> bool:
    try:
        with socket.create_connection((host, int(port)), timeout=0.4):
            return True
    except (OSError, TypeError, ValueError):
        return False


def detect_mode(requested: str = "auto") -> dict[str, Any]:
    """Return capability report without changing any state."""
    requested = (requested or "auto").strip().lower()
    if requested not in {"auto", "desktop", "vnc", "off"}:
        requested = "auto"

    display = _has_display()
    browser = _browser_binary()
    xvfb = _which("Xvfb")
    x11vnc = _which("x11vnc")
    websockify = _which("websockify")
    novnc = _novnc_web_root()

    missing_vnc = []
    if not xvfb:
        missing_vnc.append("Xvfb")
    if not x11vnc:
        missing_vnc.append("x11vnc")
    if not websockify:
        missing_vnc.append("websockify")
    if not novnc:
        missing_vnc.append("novnc")
    if not browser:
        missing_vnc.append("chromium (playwright install chromium)")

    if requested == "off":
        effective = "off"
    elif requested == "desktop":
        effective = "desktop" if (display or browser) else "unavailable"
    elif requested == "vnc":
        effective = "vnc" if not missing_vnc else "unavailable"
    else:  # auto
        if display:
            effective = "desktop"
        elif not missing_vnc:
            effective = "vnc"
        else:
            effective = "unavailable"

    return {
        "ok": True,
        "requested": requested,
        "mode": effective,
        "display": display,
        "browser_binary": browser,
        "vnc": {
            "ready": not missing_vnc,
            "missing": missing_vnc,
            "xvfb": xvfb,
            "x11vnc": x11vnc,
            "websockify": websockify,
            "novnc_web_root": novnc,
        },
        "install_hint": (
            "sudo env -u LD_LIBRARY_PATH apt-get update && "
            "sudo env -u LD_LIBRARY_PATH apt-get install -y xvfb x11vnc websockify novnc"
            + (
                ""
                if browser
                else "; cd /opt/QwenPaw && env -u LD_LIBRARY_PATH .venv/bin/playwright install chromium"
            )
            if missing_vnc
            else ""
        ),
    }


def vnc_status() -> dict[str, Any]:
    """Report/verify the running VNC stack without starting it."""
    state = _load_state()
    pids = state.get("pids", {}) if isinstance(state.get("pids"), dict) else {}
    alive = {name: _pid_alive(pid) for name, pid in pids.items()}
    cdp_port = state.get("cdp_port", _DEFAULT_CDP_PORT)
    novnc_port = state.get("novnc_port", _DEFAULT_NOVNC_PORT)
    running = (
        all(
            alive.get(name, False)
            for name in ("xvfb", "chrome", "x11vnc", "websockify")
        )
        and _port_open(cdp_port)
        and _port_open(novnc_port, "0.0.0.0")
    )
    return {
        "ok": True,
        "running": running,
        "processes": alive,
        "display": state.get("display", _DEFAULT_DISPLAY),
        "cdp_port": cdp_port,
        "vnc_port": state.get("vnc_port", _DEFAULT_VNC_PORT),
        "novnc_port": novnc_port,
        "novnc_url": state.get("novnc_url") if running else None,
    }


def _local_ip() -> str:
    """Best-effort LAN IP so the user can reach noVNC from their own browser."""
    sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        sock.connect(("8.8.8.8", 80))
        return sock.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        sock.close()


async def _spawn(
    name: str,
    argv: list[str],
    env: dict[str, str] | None = None,
) -> asyncio.subprocess.Process:
    _LOG_DIR.mkdir(parents=True, exist_ok=True)
    log = open(_LOG_DIR / f"{name}.log", "ab")
    try:
        return await asyncio.create_subprocess_exec(
            *argv,
            stdout=log,
            stderr=asyncio.subprocess.STDOUT,
            env=env,
            start_new_session=True,
        )
    finally:
        log.close()


async def ensure_vnc(
    *,
    display: str = _DEFAULT_DISPLAY,
    cdp_port: int = _DEFAULT_CDP_PORT,
    vnc_port: int = _DEFAULT_VNC_PORT,
    novnc_port: int = _DEFAULT_NOVNC_PORT,
    host: str | None = None,
) -> dict[str, Any]:
    """Start (or reuse) the virtual-display browser stack. Returns status."""
    status = vnc_status()
    if status["running"]:
        return status
    # Clean up stale processes from a previous, partially dead stack.
    await stop_vnc()

    report = detect_mode("vnc")
    if report["mode"] != "vnc":
        return {
            "ok": False,
            "error": "VNC mode dependencies missing: "
            + ", ".join(report["vnc"]["missing"]),
            "install_hint": report["install_hint"],
        }
    v = report["vnc"]
    browser = report["browser_binary"]

    _STATE_DIR.mkdir(parents=True, exist_ok=True)
    _PROFILE_DIR.mkdir(parents=True, exist_ok=True)
    host = (host or _local_ip()).strip()

    env = os.environ.copy()
    env["DISPLAY"] = display
    env["HOME"] = str(Path.home())

    procs: dict[str, int] = {}
    steps = [
        (
            "xvfb",
            [
                v["xvfb"],
                display,
                "-screen",
                "0",
                "1440x900x24",
                "-nolisten",
                "tcp",
            ],
        ),
        (
            "chrome",
            [
                browser,
                "--no-sandbox",
                "--disable-gpu",
                "--disable-dev-shm-usage",
                f"--remote-debugging-port={cdp_port}",
                f"--user-data-dir={_PROFILE_DIR}",
                "--no-first-run",
                "--no-default-browser-check",
                "--window-size=1440,900",
                "about:blank",
            ],
        ),
        (
            "x11vnc",
            [
                v["x11vnc"],
                "-display",
                display,
                "-rfbport",
                str(vnc_port),
                "-forever",
                "-shared",
                "-nopw",
            ],
        ),
        (
            "websockify",
            [
                v["websockify"],
                f"--web={v['novnc_web_root']}",
                str(novnc_port),
                f"127.0.0.1:{vnc_port}",
            ],
        ),
    ]
    for name, argv in steps:
        proc = await _spawn(name, argv, env)
        procs[name] = proc.pid
        # Give each service a short window to bind its port before the next.
        await asyncio.sleep(0.6)

    state = {
        "pids": procs,
        "display": display,
        "cdp_port": cdp_port,
        "vnc_port": vnc_port,
        "novnc_port": novnc_port,
        "novnc_url": f"http://{host}:{novnc_port}/vnc.html?autoconnect=1",
    }
    _save_state(state)
    await asyncio.sleep(1.0)
    return vnc_status()


async def stop_vnc() -> dict[str, Any]:
    state = _load_state()
    pids = state.get("pids", {}) if isinstance(state.get("pids"), dict) else {}
    stopped = []
    for name, pid in pids.items():
        if not _pid_alive(pid):
            continue
        try:
            os.kill(int(pid), signal.SIGTERM)
            stopped.append(name)
        except OSError:
            pass
    if _STATE_FILE.exists():
        try:
            _STATE_FILE.unlink()
        except OSError:
            pass
    return {"ok": True, "stopped": stopped}


async def _cdp_navigate(cdp_port: int, url: str) -> dict[str, Any]:
    """Navigate the running Chromium to url over CDP; url never touches disk/argv."""
    import urllib.request

    with urllib.request.urlopen(
        f"http://127.0.0.1:{cdp_port}/json/list",
        timeout=5,
    ) as resp:
        targets = json.loads(resp.read().decode("utf-8", "replace"))
    pages = [t for t in targets if t.get("type") == "page"]
    if not pages:
        return {"ok": False, "error": "no Chromium page target available"}
    ws_url = pages[0].get("webSocketDebuggerUrl")
    if not ws_url:
        return {"ok": False, "error": "CDP page has no webSocketDebuggerUrl"}

    import websocket  # websocket-client, present in QwenPaw venv

    ws = websocket.create_connection(ws_url, timeout=8)
    try:
        ws.send(
            json.dumps(
                {"id": 1, "method": "Page.navigate", "params": {"url": url}},
            ),
        )
        deadline = 8.0
        while deadline > 0:
            raw = ws.recv()
            msg = json.loads(raw)
            if msg.get("id") == 1:
                if msg.get("error"):
                    return {"ok": False, "error": str(msg["error"])}
                return {
                    "ok": True,
                    "frameId": msg.get("result", {}).get("frameId"),
                }
            deadline -= 0.2
        return {"ok": False, "error": "CDP navigate timeout"}
    finally:
        ws.close()


def extract_first_url(text: str) -> str | None:
    match = _URL_RE.search(text or "")
    return match.group(0).rstrip(".,);]") if match else None


def redact_urls(text: str) -> str:
    return _URL_RE.sub("<url-redacted>", text or "")


async def present(
    url: str,
    *,
    mode: str = "auto",
    display: str = _DEFAULT_DISPLAY,
    cdp_port: int = _DEFAULT_CDP_PORT,
    vnc_port: int = _DEFAULT_VNC_PORT,
    novnc_port: int = _DEFAULT_NOVNC_PORT,
    host: str | None = None,
) -> dict[str, Any]:
    """Open url in the selected mode. Returns only safe, url-free metadata."""
    url = (url or "").strip()
    if not url.startswith(("http://", "https://")):
        return {"ok": False, "error": "only http/https URLs can be presented"}
    report = detect_mode(mode)
    effective = report["mode"]
    if effective == "off":
        return {
            "ok": False,
            "error": "browser presentation disabled (mode=off)",
        }
    if effective == "unavailable":
        return {
            "ok": False,
            "error": "no usable browser mode",
            "detail": report,
            "install_hint": report["install_hint"],
        }
    if effective == "desktop":
        webbrowser = __import__("webbrowser")
        opened = webbrowser.open(url)
        return {
            "ok": bool(opened),
            "mode": "desktop",
            "message": (
                "已在服务器桌面打开浏览器页面，请在服务器上继续操作。"
                if opened
                else "无法在当前桌面打开浏览器，请改用 mode=vnc 或检查系统默认浏览器配置。"
            ),
        }

    # vnc mode
    status = await ensure_vnc(
        display=display,
        cdp_port=cdp_port,
        vnc_port=vnc_port,
        novnc_port=novnc_port,
        host=host,
    )
    if not status.get("running"):
        return {
            "ok": False,
            "error": "failed to start VNC stack",
            "detail": status,
        }
    nav = await _cdp_navigate(cdp_port, url)
    if not nav.get("ok"):
        return {
            "ok": False,
            "error": "browser opened but navigation failed",
            "detail": nav,
        }
    return {
        "ok": True,
        "mode": "vnc",
        "novnc_url": status.get("novnc_url"),
        "message": (
            "已在你可见的浏览器中打开该页面。请在你自己的浏览器打开下面的 noVNC 地址查看并继续操作；"
            "该链接是本次会话的访问入口，不要写入文件、日志或长期记忆。"
        ),
    }


__all__ = [
    "detect_mode",
    "vnc_status",
    "ensure_vnc",
    "stop_vnc",
    "present",
    "extract_first_url",
    "redact_urls",
]
