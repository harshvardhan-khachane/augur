"""One LLM task at a time, first come first served.

A task (a project's write-up, one Ask question) takes a ticket and waits for its turn, so two people
pressing "Write with LLM" never make the local model juggle two jobs. Inside a process the order is
strict FIFO (a condition variable over a list of tickets). Across processes a lock file in the data
folder makes the holder exclusive, so `augur enrich` in a terminal and the web UI never run at once.
A crashed process releases its lock automatically (the OS drops it with the file handle).

A task that is still waiting can be cancelled through its CancelToken; once it holds the LLM it runs to
the end.
"""
from __future__ import annotations

import itertools
import json
import os
import threading
import time
from contextlib import contextmanager
from dataclasses import dataclass
from typing import Callable

from . import config


@dataclass
class Ticket:
    id: int
    label: str
    kind: str  # enrich | ask | call
    pid: int | None
    created: float
    started: float | None = None
    external_wait: bool = False  # our turn here, but another augur process holds the LLM
    holding: bool = False  # has the LLM: too late to cancel
    done: bool = False


class Cancelled(Exception):
    """Raised by slot() when the task was cancelled before it got the LLM."""


class CancelToken:
    """Handed to slot() by whoever starts a task, so someone else can take it out of the queue."""

    __slots__ = ("requested", "ticket")

    def __init__(self) -> None:
        self.requested = False
        self.ticket: Ticket | None = None


_cv = threading.Condition()
_waiting: list[Ticket] = []  # head is next
_running: Ticket | None = None
_ids = itertools.count(1)
_local = threading.local()


def _view(t: Ticket) -> dict:
    now = time.time()
    return {"id": t.id, "label": t.label, "kind": t.kind, "pid": t.pid,
            "secs": round(now - (t.started or t.created)), "running": t.started is not None and not t.external_wait}


def held() -> bool:
    """True inside a slot on this thread (LLM calls made there don't queue again)."""
    return bool(getattr(_local, "held", False))


def snapshot() -> dict:
    with _cv:
        running = _view(_running) if _running else None
        waiting = [_view(t) for t in _waiting]
    ext = _holder() if running is None or (_running and _running.external_wait) else None
    return {"running": running, "waiting": waiting, "external": ext, "busy": bool(running or waiting or ext)}


def pending() -> int:
    """Tasks ahead of one that joins now."""
    with _cv:
        return len(_waiting) + (1 if _running else 0)


def cancel(token: CancelToken) -> bool:
    """Take a task out of the queue. False if it already has the LLM or has finished. A task that hasn't
    joined the queue yet is cancelled as it joins."""
    with _cv:
        t = token.ticket
        if t is not None and (t.holding or t.done):
            return False
        token.requested = True
        _cv.notify_all()
        return True


def describe(ahead: list[dict]) -> str:
    if not ahead:
        return "nothing ahead"
    first = ahead[0]
    who = first["label"] + (" (from another augur process)" if first.get("external") else "")
    more = len(ahead) - 1
    return f"{'busy with' if first.get('running', True) else 'next is'} {who}" + (f", then {more} more" if more > 0 else "")


@contextmanager
def slot(label: str, *, kind: str = "task", pid: int | None = None,
         on_wait: Callable[[list[dict]], None] | None = None, poll: float = 1.0,
         cancel: CancelToken | None = None):
    """Wait for the LLM, then hold it for the body of the `with`. `on_wait(ahead)` is called whenever the
    list of tasks ahead changes (never if the LLM is free straight away). Raises Cancelled, before the
    body runs, if `cancel` is cancelled while the task waits."""
    global _running
    if held():  # nested use on the same thread: already ours
        yield None
        return
    t = Ticket(next(_ids), label, kind, pid, time.time())
    lock = _FileLock(config.DATA / "llm.lock")

    def check() -> None:  # call with _cv held
        if cancel is not None and cancel.requested:
            raise Cancelled(label)

    with _cv:
        check()
        if cancel is not None:
            cancel.ticket = t
        _waiting.append(t)
    try:
        last = None
        while True:  # 1) our turn inside this process
            with _cv:
                check()
                if _running is None and _waiting and _waiting[0] is t:
                    _waiting.pop(0)
                    _running, t.started = t, time.time()
                    break
                ahead = ([_view(_running)] if _running else []) + [_view(x) for x in _waiting[: _waiting.index(t)]]
                key = tuple((a["id"], a["running"]) for a in ahead)  # report "next is B" → "busy with B"
                if key == last:
                    _cv.wait(timeout=poll)
                    continue
            last = key
            if on_wait:
                on_wait(ahead)
        while True:  # 2) no other augur process is using it
            with _cv:
                check()
            if lock.try_acquire():
                with _cv:
                    if cancel is not None and cancel.requested:
                        lock.release()
                        raise Cancelled(label)
                    t.holding, t.external_wait, t.started = True, False, time.time()
                break
            t.external_wait = True
            if on_wait and last != "external":
                h = _holder() or {"label": "another augur process"}
                on_wait([{"id": 0, "label": h.get("label") or "another augur process", "kind": h.get("kind", ""),
                          "secs": round(time.time() - (h.get("since") or time.time())), "running": True, "external": True}])
                last = "external"
            with _cv:
                _cv.wait(timeout=poll)  # a cancel wakes this early
        _write_holder(t)
        _local.held = True
        try:
            yield t
        finally:
            _local.held = False
            _clear_holder()
            lock.release()
    finally:
        with _cv:
            t.holding, t.done = False, True
            if t in _waiting:
                _waiting.remove(t)
            if _running is t:
                _running = None
            _cv.notify_all()


# --------------------------------------------------------------------------- cross-process lock
class _FileLock:
    def __init__(self, path):
        self.path, self.f = path, None

    def try_acquire(self) -> bool:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        f = open(self.path, "a+b")
        try:
            if os.name == "nt":
                import msvcrt

                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl

                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            f.close()
            return False
        self.f = f
        return True

    def release(self) -> None:
        if not self.f:
            return
        try:
            if os.name == "nt":
                import msvcrt

                self.f.seek(0)
                msvcrt.locking(self.f.fileno(), msvcrt.LK_UNLCK, 1)
            else:
                import fcntl

                fcntl.flock(self.f.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        finally:
            self.f.close()
            self.f = None


# who holds the lock, for the people waiting (the locked byte itself can't be read on Windows)
def _holder_path():
    return config.DATA / "llm.holder.json"


def _write_holder(t: Ticket) -> None:
    try:
        _holder_path().write_text(json.dumps({"label": t.label, "kind": t.kind, "os_pid": os.getpid(), "since": time.time()}))
    except OSError:
        pass


def _clear_holder() -> None:
    try:
        _holder_path().unlink()
    except OSError:
        pass


def _holder() -> dict | None:
    """The task another process is running, if any."""
    try:
        h = json.loads(_holder_path().read_text())
    except (OSError, ValueError):
        return None
    if h.get("os_pid") == os.getpid():
        return None
    probe = _FileLock(config.DATA / "llm.lock")
    if probe.try_acquire():  # nobody holds it: the file is left over from a crash
        probe.release()
        return None
    return h
