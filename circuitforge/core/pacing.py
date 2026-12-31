"""Lets long calculations on another thread step aside.

Python runs one thread at a time. A calculation in the background would make
every call of the window wait for its turn, which is worse than a short freeze.
So the window calls :func:`hold` while it has something to do and
:func:`release` when it is idle, and calculations call :func:`breathe` often.
On the thread of the window, and when nobody holds, that does nothing.
"""

from __future__ import annotations

import threading
import time

#: A calculation that had to wait this many seconds may go on for GRACE seconds
#: whatever happens, so that it always comes to an end.
PATIENCE = 0.1
GRACE = 0.05

_free = threading.Event()
_free.set()
_holder: int | None = None
_grace_until = 0.0
_cancelled: set[int] = set()


class Cancelled(Exception):
    """Raised inside a calculation whose result is no longer wanted."""


def hold() -> None:
    """Make calculations on other threads wait."""
    global _holder
    _holder = threading.get_ident()
    _free.clear()


def release() -> None:
    global _holder
    _holder = None
    _free.set()


def cancel(thread: threading.Thread) -> None:
    """Stop the calculation on a thread at its next :func:`breathe`."""
    if thread.ident is not None and thread.is_alive():
        _cancelled.add(thread.ident)


def finished() -> None:
    """To be called at the end of a thread that can be cancelled."""
    _cancelled.discard(threading.get_ident())


def breathe() -> None:
    global _grace_until
    if _holder is None and not _cancelled:
        return
    me = threading.get_ident()
    if me in _cancelled:
        raise Cancelled
    if _holder in (None, me) or time.perf_counter() < _grace_until:
        return
    if not _free.wait(PATIENCE):
        _grace_until = time.perf_counter() + GRACE
    if me in _cancelled:
        raise Cancelled
