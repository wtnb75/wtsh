"""Records of managed worktrees, and the locks that protect them."""

import fcntl
import json
import os
import re
import secrets
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass
from datetime import datetime
from pathlib import Path

from .errors import WtshError
from .git import Repo, git

MARKER = "wtsh-name"
_NAME_CHARS = "A-Za-z0-9._-"


@dataclass
class Record:
    name: str
    branch: str
    base: str
    owns_branch: bool


def validate_name(name: str) -> None:
    ok = re.fullmatch(f"[{_NAME_CHARS}]+", name) and not name.startswith("-")
    if ok:
        check = git(Path.cwd(), "check-ref-format", "--branch", f"wtsh/{name}", check=False)
        ok = check.returncode == 0
    if not ok:
        raise WtshError(f"invalid name: {name!r}")


def auto_name() -> str:
    return f"{datetime.now():%Y%m%d-%H%M%S}-{secrets.token_hex(2)}"


def name_from_branch(branch: str) -> str:
    return re.sub(f"[^{_NAME_CHARS}]", "-", branch)


class SessionLock:
    """A flock. Convert between modes only while holding Store.mutex().

    The exception is waiting out woken waiters on a setup lock: nothing is done under the
    converted lock, which is closed right away.
    """

    def __init__(self, path: Path) -> None:
        self._fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)

    def fileno(self) -> int:
        return self._fd

    def _try(self, operation: int) -> bool:
        try:
            fcntl.flock(self._fd, operation | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True

    def try_shared(self) -> bool:
        return self._try(fcntl.LOCK_SH)

    def try_exclusive(self) -> bool:
        return self._try(fcntl.LOCK_EX)

    def wait_shared(self) -> None:
        fcntl.flock(self._fd, fcntl.LOCK_SH)

    def wait_exclusive(self) -> None:
        fcntl.flock(self._fd, fcntl.LOCK_EX)

    def mark_unfinished(self, unfinished: bool) -> None:
        """Record in a setup lock file whether its worktree may be half set up."""
        os.ftruncate(self._fd, 0)
        if unfinished:
            os.pwrite(self._fd, b"unfinished", 0)

    def is_unfinished(self) -> bool:
        return os.fstat(self._fd).st_size > 0

    def close(self) -> None:
        if self._fd >= 0:
            os.close(self._fd)
            self._fd = -1


class Store:
    def __init__(self, repo: Repo) -> None:
        self._common = repo.common_dir
        self._root = repo.common_dir / "wtsh"
        self._records = self._root / "records"
        self._locks = self._root / "locks"

    def _record_path(self, name: str) -> Path:
        return self._records / f"{name}.json"

    def load(self, name: str) -> Record | None:
        try:
            text = self._record_path(name).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None
        try:
            return Record(**json.loads(text))
        except (ValueError, TypeError) as e:
            raise WtshError(f"broken record: {self._record_path(name)}: {e}") from e

    def save(self, record: Record) -> None:
        self._records.mkdir(parents=True, exist_ok=True)
        path = self._record_path(record.name)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
        tmp.write_text(json.dumps(asdict(record)), encoding="utf-8")
        os.replace(tmp, path)

    def delete(self, name: str) -> None:
        self._record_path(name).unlink(missing_ok=True)

    def all(self) -> list[Record]:
        names = sorted(p.name.removesuffix(".json") for p in self._records.glob("*.json"))
        return [record for name in names if (record := self.load(name))]

    @contextmanager
    def mutex(self) -> Iterator[None]:
        self._root.mkdir(parents=True, exist_ok=True)
        with open(self._root / "repo.lock", "w") as f:
            fcntl.flock(f, fcntl.LOCK_EX)
            yield

    def lock(self, name: str) -> SessionLock:
        self._locks.mkdir(parents=True, exist_ok=True)
        return SessionLock(self._locks / f"{name}.lock")

    def setup_lock(self, name: str) -> SessionLock:
        """Held exclusively while `name` is set up, to tell that apart from a cleanup."""
        self._locks.mkdir(parents=True, exist_ok=True)
        return SessionLock(self._locks / f"{name}.setup")

    def is_running(self, name: str) -> bool:
        """Check whether a session holds `name`. Call this while holding mutex()."""
        probe = self.lock(name)
        try:
            return not probe.try_exclusive()
        finally:
            probe.close()

    def is_unfinished(self, name: str) -> bool:
        """Check whether a killed run left `name` half set up. Call this while holding mutex()."""
        probe = self.setup_lock(name)
        try:
            return probe.is_unfinished()
        finally:
            probe.close()

    def _admin_dir(self, worktree: Path) -> Path:
        return Path(git(worktree, "rev-parse", "--absolute-git-dir").stdout.rstrip("\n"))

    def mark(self, worktree: Path, name: str) -> None:
        (self._admin_dir(worktree) / MARKER).write_text(name, encoding="utf-8")

    def name_of(self, worktree: Path) -> str | None:
        try:
            return (self._admin_dir(worktree) / MARKER).read_text(encoding="utf-8")
        except FileNotFoundError:
            return None

    def find_worktree(self, name: str) -> Path | None:
        """Return the worktree marked `name`. The directory itself may be gone."""
        for marker in self._common.glob(f"worktrees/*/{MARKER}"):
            if marker.read_text(encoding="utf-8") == name:
                gitfile = (marker.parent / "gitdir").read_text().rstrip("\n")
                return (marker.parent / gitfile).resolve().parent
        return None
