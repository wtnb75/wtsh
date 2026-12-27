"""Run the user's command, handling signals and the terminal."""

import fcntl
import logging
import os
import signal
import subprocess
import sys
import termios
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path

from .errors import WtshError
from .state import SessionLock

log = logging.getLogger(__name__)

# In the foreground of a terminal, the terminal delivers these to the child too, so wtsh
# only has to survive them. Without that terminal nobody else does, so wtsh forwards them.
_TERMINAL_KEYS = (signal.SIGINT, signal.SIGQUIT)
_FORWARDED = (signal.SIGTERM, signal.SIGHUP)


@dataclass(frozen=True)
class ChildResult:
    code: int
    interrupted: bool


def start_dir(repo_toplevel: Path, cwd: Path, workspace: Path) -> Path:
    if cwd.is_relative_to(repo_toplevel):
        candidate = workspace / cwd.relative_to(repo_toplevel)
        if candidate.is_dir():
            return candidate
    return workspace


def save_terminal():
    try:
        fd = sys.stdin.fileno()
        # A background wtsh must not touch a terminal that belongs to someone else.
        if not os.isatty(fd) or os.tcgetpgrp(fd) != os.getpgrp():
            return None
        return fd, termios.tcgetattr(fd), fcntl.fcntl(fd, fcntl.F_GETFL)
    except (OSError, ValueError, termios.error):
        return None


def restore_terminal(saved) -> None:
    if saved is None:
        return
    fd, attributes, flags = saved
    # A job-control shell takes the terminal for itself and keeps it if it is killed.
    previous = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
    try:
        if os.tcgetpgrp(fd) != os.getpgrp():
            os.tcsetpgrp(fd, os.getpgrp())
        termios.tcsetattr(fd, termios.TCSADRAIN, attributes)
        fcntl.fcntl(fd, fcntl.F_SETFL, flags)  # e.g. O_NONBLOCK left behind
    except (OSError, termios.error):
        pass
    finally:
        signal.signal(signal.SIGTTOU, previous)


def run_child(
    argv: Sequence[str], cwd: Path, env: Mapping[str, str], lock: SessionLock | None = None
) -> ChildResult:
    # The child inherits the session lock, so that it stays held if wtsh is killed.
    pass_fds = () if lock is None else (lock.fileno(),)
    process: subprocess.Popen | None = None
    received: list[int] = []

    saved = save_terminal()

    def forward(signum, frame):
        if signum in _TERMINAL_KEYS and saved is not None:
            return  # the terminal has sent it to the child as well

        received.append(signum)
        if process is not None:
            process.send_signal(signum)

    previous = {}
    handlers = dict.fromkeys((*_TERMINAL_KEYS, *_FORWARDED), forward)
    try:
        for signum, handler in handlers.items():
            # An ignored signal stays ignored, for wtsh and for the child.
            if signal.getsignal(signum) != signal.SIG_IGN:
                previous[signum] = signal.signal(signum, handler)
        try:
            process = subprocess.Popen(list(argv), cwd=cwd, env=dict(env), pass_fds=pass_fds)
        except OSError as e:
            # A `before` hook can remove it, and Popen reports that like a missing command.
            if not cwd.is_dir():
                raise WtshError(f"cannot run {argv[0]}: the directory does not exist: {cwd}") from e
            if isinstance(e, FileNotFoundError):
                log.error("command not found: %s", argv[0])
                return ChildResult(127, bool(received))
            raise WtshError(f"cannot run {argv[0]}: {e}") from e
        for signum in list(received):  # arrived before the child existed
            process.send_signal(signum)
        code = process.wait()
    finally:
        for signum, handler in previous.items():
            signal.signal(signum, handler)
        restore_terminal(saved)
    return ChildResult(128 - code if code < 0 else code, bool(received))
