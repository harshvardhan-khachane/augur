"""Keep the local Firecrawl + SearXNG stack (Docker in WSL) running while augur needs it.

WSL stops its VM a few seconds after the last Windows-side process detaches, which takes Docker down with it.
A hidden `wsl … sleep infinity` keep-alive process holds it open; `augur stack down` releases it.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time

import httpx

from . import config

PID_FILE = config.DATA / "stack.pid"
_lock = threading.Lock()


def _distro() -> str:
    return str(config.get("stack_distro") or "Ubuntu")


def searxng_up(timeout: float = 2.0) -> bool:
    url = str(config.get("searxng_url") or "").rstrip("/")
    if not url:
        return False
    try:
        return httpx.get(url + "/healthz", timeout=timeout).status_code < 500
    except Exception:  # noqa: BLE001
        try:
            return httpx.get(url + "/", timeout=timeout).status_code < 500
        except Exception:  # noqa: BLE001
            return False


def firecrawl_up(timeout: float = 2.0) -> bool:
    url = str(config.get("firecrawl_url") or "").rstrip("/")
    try:
        return bool(url) and httpx.get(url + "/", timeout=timeout).status_code < 500
    except Exception:  # noqa: BLE001
        return False


def _keepalive_alive() -> bool:
    try:
        pid = int(PID_FILE.read_text().strip())
    except (OSError, ValueError):
        return False
    try:
        out = subprocess.run(["tasklist", "/FI", f"PID eq {pid}", "/NH"], capture_output=True, text=True, timeout=10).stdout
        return str(pid) in out
    except Exception:  # noqa: BLE001
        return False


def ensure_up(wait: float = 120, log=None) -> bool:
    """Start the stack if it's configured for autostart and not reachable. Returns True when SearXNG answers."""
    if not config.get("stack_autostart"):
        return searxng_up()
    with _lock:
        if searxng_up():
            return True
        if not _keepalive_alive():
            if log:
                log("Starting local Firecrawl + SearXNG (Docker in WSL)…")
            flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
            p = subprocess.Popen(
                ["wsl", "-d", _distro(), "-u", "root", "--", "bash", "-lc",
                 "cd /opt/augur-stack && docker compose up -d >/dev/null 2>&1; exec sleep infinity"],
                stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, creationflags=flags)
            config.DATA.mkdir(parents=True, exist_ok=True)
            PID_FILE.write_text(str(p.pid))
        t0 = time.time()
        while time.time() - t0 < wait:
            if searxng_up():
                return True
            time.sleep(2)
        return False


def down() -> None:
    subprocess.run(["wsl", "-d", _distro(), "-u", "root", "--", "bash", "-lc", "cd /opt/augur-stack && docker compose stop"],
                   capture_output=True, timeout=180)
    try:
        pid = int(PID_FILE.read_text().strip())
        subprocess.run(["taskkill", "/PID", str(pid), "/T", "/F"], capture_output=True, timeout=20)
    except (OSError, ValueError):
        pass
    try:
        os.remove(PID_FILE)
    except OSError:
        pass
