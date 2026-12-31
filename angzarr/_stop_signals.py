"""The signals that tell a process to stop, heard whatever its main thread does."""

from __future__ import annotations

import contextlib
import os
import signal
import socket
from typing import Self

_STOPS = (signal.SIGTERM, signal.SIGINT)


class StopSignals:
    """SIGTERM and SIGINT, heard from when this is entered, on the main thread,
    until it is left. Python runs a signal's handler on the main thread alone,
    which may be held; it writes the signal's number to a socket from whichever
    thread has it."""

    def __enter__(self) -> Self:
        self._hears, self._tells = socket.socketpair()
        self._tells.setblocking(False)
        self._woken = signal.set_wakeup_fd(
            self._tells.fileno(), warn_on_full_buffer=False
        )
        if hasattr(os, "register_at_fork"):
            os.register_at_fork(after_in_child=self._forget)
        self._previous = {
            sig: signal.signal(sig, lambda _signum, _frame: None) for sig in _STOPS
        }
        return self

    def __exit__(self, *exc) -> None:
        self.restore()
        signal.set_wakeup_fd(self._woken)
        self._tells.close()

    def _forget(self) -> None:
        """In a fork: a signal does to it what it did before this was entered, and
        is not told to the process that hears, whose socket it has too. (From
        Python 3.12 asyncio sees to the socket.)"""
        if self._tells.fileno() >= 0:
            signal.set_wakeup_fd(-1)
            self.restore()

    def restore(self) -> None:
        """Give each signal the handler back that it had."""
        for sig, handler in self._previous.items():
            signal.signal(sig, handler)

    def heard(self) -> bool:
        """Wait, on one thread, for a signal; False once this is left."""
        with self._hears:
            while signum := self._hears.recv(1):
                if signum[0] in _STOPS:
                    return True
        return False

    def tell(self) -> None:
        """As if a signal came, from any thread; nothing once this is left."""
        with contextlib.suppress(OSError):
            self._tells.send(bytes([signal.SIGTERM]))
