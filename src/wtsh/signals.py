"""Turn termination signals into exceptions while a worktree is being set up."""

import signal
from collections.abc import Iterator
from contextlib import contextmanager

_TERMINATING = (signal.SIGTERM, signal.SIGHUP)


class Terminated(KeyboardInterrupt):
    def __init__(self, signum: int) -> None:
        super().__init__(signum)
        self.signum = signum


@contextmanager
def _handled(signums: tuple[int, ...], handler) -> Iterator[None]:
    previous = {}
    try:
        for signum in signums:
            # An ignored signal stays ignored (nohup).
            if signal.getsignal(signum) != signal.SIG_IGN:
                previous[signum] = signal.signal(signum, handler)
        yield
    finally:
        for signum, old in previous.items():
            signal.signal(signum, old)


def _raise(signum, frame):
    raise Terminated(signum)


def interruptible():
    """Raise Terminated on SIGTERM or SIGHUP, so that cleanup handlers run."""
    return _handled(_TERMINATING, _raise)


def uninterrupted():
    """Keep further signals from cutting a rollback short."""
    return _handled((*_TERMINATING, signal.SIGINT), lambda signum, frame: None)
