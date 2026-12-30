"""Preparation of a new worktree: `.wtsh.toml`, file copies and setup commands."""

import ctypes
import fcntl
import logging
import os
import shutil
import signal
import stat
import subprocess
import sys
import time
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .errors import WtshError
from .git import git, without_git_local_vars
from .logs import ENV_VAR as LOG_LEVEL_VAR
from .runner import restore_terminal, save_terminal
from .signals import interruptible, uninterrupted

log = logging.getLogger(__name__)

CONFIG_FILE = ".wtsh.toml"
INCLUDE_FILE = ".worktreeinclude"
_NEVER_COPIED = {".git", ".wtsh"}
_GRACE_SECONDS = 3.0
_RESEND_SECONDS = 2.0
_RESEND_INTERVAL = 0.1
# Used when `fcntl.FICLONE` is missing, as on Python 3.11. Where an architecture
# numbers it differently, the ioctl fails and the file is copied.
_FICLONE = 0x40049409


@dataclass(frozen=True)
class Config:
    copy: tuple[str, ...] = ()
    setup: tuple[str, ...] = ()
    before: tuple[str, ...] = ()
    after: tuple[str, ...] = ()
    teardown: tuple[str, ...] = ()
    exclude: tuple[str, ...] = ()


_KEYS = {"copy", "exclude", "setup", "before", "after", "teardown"}
_OS_NAMES = ("linux", "darwin")


def _check_table(data: dict[str, object], where: str) -> dict[str, list[str]]:
    unknown = sorted(data.keys() - _KEYS)
    if unknown:
        raise WtshError(f"{where}: unknown key: {', '.join(unknown)}")
    for key, value in data.items():
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise WtshError(f"{where}: {key} must be an array of strings")
    for pattern in data.get("copy", []):
        path = PurePosixPath(pattern)
        if not path.parts or path.is_absolute() or ".." in path.parts:
            raise WtshError(f"{where}: copy must stay inside the repository: {pattern!r}")
        for part in path.parts:
            if "**" in part and part != "**":
                raise WtshError(
                    f"{where}: copy glob must not contain ** "
                    f"except as a whole path element: {pattern!r}"
                )
    return data


def load_config(root: Path) -> Config:
    """Read the config, appending the section of the running OS to the top level."""
    try:
        text = (root / CONFIG_FILE).read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except FileNotFoundError:
        return Config()
    except (OSError, ValueError) as e:
        raise WtshError(f"{CONFIG_FILE}: {e}") from e
    sections = data.pop("os", {})
    if not isinstance(sections, dict):
        raise WtshError(f"{CONFIG_FILE}: os must be a table")
    unknown = sorted(sections.keys() - set(_OS_NAMES))
    if unknown:
        raise WtshError(f"{CONFIG_FILE}: unknown OS: {', '.join(unknown)}")
    merged = _check_table(data, CONFIG_FILE)
    # Every section is checked, so that a mistake shows up on any OS.
    for name, section in sections.items():
        where = f"{CONFIG_FILE}: os.{name}"
        if not isinstance(section, dict):
            raise WtshError(f"{where} must be a table")
        _check_table(section, where)
        if sys.platform.startswith(name):
            for key, value in section.items():
                merged[key] = merged.get(key, []) + value
    return Config(**{key: tuple(value) for key, value in merged.items()})


def _ignored(src: Path, *args: str) -> set[str]:
    out = git(src, "ls-files", "-z", "-i", *args).stdout
    return {path for path in out.split("\0") if path}


def _included_files(src: Path) -> list[Path]:
    if not (src / INCLUDE_FILE).is_file():
        return []
    matched = _ignored(src, "-o", f"--exclude-from={INCLUDE_FILE}")
    paths = sorted(matched & _ignored(src, "-o", "--exclude-standard"))
    # A trailing slash marks a nested repository, which git does not look into.
    return [src / p for p in paths if not p.endswith("/")]


def _excluded_paths(src: Path, patterns: tuple[str, ...]) -> set[str]:
    """Return the files matching `patterns`, tracked or not."""
    paths = _ignored(src, "-c", "-o", *(f"--exclude={p}" for p in patterns))
    # A nested repository is listed as `dir/`.
    return {p.rstrip("/") for p in paths}


def _matches_any_depth(pattern: str) -> bool:
    body = pattern.removeprefix("!")
    return body.startswith("**/") or "/" not in body.rstrip("/")


class _Exclusions:
    """The paths not to copy. git does not look into nested repositories and submodules,
    so each one is asked on its own, with the patterns that are not tied to the top level.
    """

    def __init__(self, src: Path, patterns: tuple[str, ...]) -> None:
        self._src = src
        self._nested_patterns = tuple(p for p in patterns if _matches_any_depth(p))
        self._top = _excluded_paths(src, patterns)
        self._nested: dict[Path, set[str]] = {}

    def __contains__(self, relative: Path) -> bool:
        # parents ends with ".", the top level itself.
        chain = (relative, *relative.parents[:-1])
        if any(p.as_posix() in self._top for p in chain):
            return True
        if not self._nested_patterns:
            return False
        for root in relative.parents[:-1]:
            if not (self._src / root / ".git").exists():
                continue
            if root not in self._nested:
                self._nested[root] = _excluded_paths(self._src / root, self._nested_patterns)
            inner = relative.relative_to(root)
            if any(p.as_posix() in self._nested[root] for p in (inner, *inner.parents[:-1])):
                return True
        return False


_clonefile_fn = None


def _ficlone(src: Path, dst: Path) -> bool:
    """Clone a regular file with the Linux `FICLONE` ioctl, as `copy2` would copy it."""
    # Opening a FIFO would block; `copy2` reports a special file as an error instead.
    if not stat.S_ISREG(src.lstat().st_mode):
        return False
    with open(src, "rb") as source:
        # Exclusive, so that only a file made here is ever removed.
        # Private until `copystat`: the source may not be readable by others.
        fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        cloned = False
        try:
            fcntl.ioctl(fd, getattr(fcntl, "FICLONE", _FICLONE), source.fileno())
            cloned = True
        except OSError:
            pass  # not supported here, another filesystem, and so on
        finally:
            os.close(fd)
            if not cloned:
                dst.unlink()
    if cloned:
        # FICLONE clones the content only.
        shutil.copystat(src, dst)
    return cloned


def _clone_file(src: Path, dst: Path) -> bool:
    """Clone a file with macOS `clonefile(2)` or the Linux `FICLONE` ioctl.

    On macOS, `src` may also be a directory, cloned with everything in it.
    Return False when the platform or the filesystem cannot clone, so the
    caller falls back to copying file by file. symlinks are never passed here.
    """
    global _clonefile_fn
    if sys.platform == "linux":
        return _ficlone(src, dst)
    if sys.platform != "darwin":
        return False
    if _clonefile_fn is None:
        clonefile = ctypes.CDLL(None).clonefile
        clonefile.argtypes = (ctypes.c_char_p, ctypes.c_char_p, ctypes.c_int)
        clonefile.restype = ctypes.c_int
        _clonefile_fn = clonefile
    return _clonefile_fn(os.fsencode(src), os.fsencode(dst), 0) == 0


def _copy_with_copy2(src: Path, dst: Path) -> None:
    """Copy a file with `copy2`, keeping a regular target private until its mode is copied."""
    created = False
    try:
        if stat.S_ISREG(src.lstat().st_mode):
            # Exclusive, so that only a file made here is ever removed.
            fd = os.open(dst, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            created = True
            try:
                # umask may remove the owner's write access, which `copy2` needs.
                os.fchmod(fd, 0o600)
            finally:
                os.close(fd)
        shutil.copy2(src, dst, follow_symlinks=False)
    except BaseException:
        if created:
            dst.unlink(missing_ok=True)
        raise


def _unwanted(relative: Path, excluded: _Exclusions | None) -> bool:
    if _NEVER_COPIED.intersection(relative.parts):
        return True
    return excluded is not None and relative in excluded


def _refuse_outside(src: Path, dst: Path, relative: Path) -> None:
    for root in (src, dst):
        if not (root / relative).parent.resolve().is_relative_to(root.resolve()):
            raise WtshError(f"refusing to copy outside the repository: {relative}")


class _DirectoryCloner:
    """Clones a directory with one `clonefile` call when all of it is to be copied.

    `included` is the set of files listed by `.worktreeinclude`, or None when copying
    a `copy` match, where every file is wanted.
    """

    def __init__(self, src: Path, dst: Path, excluded: _Exclusions | None) -> None:
        self._src = src
        self._dst = dst
        self._excluded = excluded
        self._checked: dict[tuple[Path, bool], bool] = {}
        self._cloned: set[Path] = set()
        self._failed: set[Path] = set()
        self._restricted: set[Path] = set()  # directories without all of u+rwx

    def covers(self, relative: Path) -> bool:
        return any(p in self._cloned for p in (relative, *relative.parents[:-1]))

    def covers_match(self, relative: Path) -> bool:
        """Like `covers`, for a `copy` match, which may go through a symlink.

        A clone keeps a symlink as a link, so what is behind it was not copied.
        """
        for path in (relative, *relative.parents[:-1]):
            if path in self._cloned:
                return True
            if path != relative and (self._src / path).is_symlink():
                return False
        return False

    def clone(self, relative: Path, included: frozenset[Path] | None = None) -> bool:
        if sys.platform != "darwin" or relative in self._failed:
            return False
        path, target = self._src / relative, self._dst / relative
        if os.path.lexists(target) or not self._clonable(relative, included):
            return False
        _refuse_outside(self._src, self._dst, relative)
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            cloned = _clone_file(path, target)
        finally:
            # Also after Ctrl-C, or the rollback could not remove the worktree.
            self._make_writable(relative)
        if cloned:
            self._cloned.add(relative)
            log.debug("copied %s", relative)
        else:
            self._failed.add(relative)
        return cloned

    def _clonable(self, relative: Path, included: frozenset[Path] | None) -> bool:
        key = (relative, included is None)
        if key not in self._checked:
            self._checked[key] = self._check(relative, included)
        return self._checked[key]

    def _check(self, relative: Path, included: frozenset[Path] | None) -> bool:
        """Whether copying file by file would copy all that is in the directory."""
        if _unwanted(relative, self._excluded):
            return False
        path = self._src / relative
        try:
            info = path.lstat()
            # A clone would keep these flags, and the worktree could not be removed.
            locked = getattr(info, "st_flags", 0) & (stat.UF_IMMUTABLE | stat.UF_APPEND)
            if not stat.S_ISDIR(info.st_mode) or locked:
                return False
            with os.scandir(path) as entries:
                children = list(entries)
            # Only a `copy` without exclusions copies empty directories.
            if not children and (included is not None or self._excluded is not None):
                return False
            for entry in children:
                child = relative / entry.name
                if entry.is_dir(follow_symlinks=False):
                    # Leave a mount point, another filesystem, to the file by file copy.
                    if entry.stat(follow_symlinks=False).st_dev != info.st_dev:
                        return False
                    if not self._clonable(child, included):
                        return False
                elif (
                    # A clone keeps a symlink as a link, but special files are not copied.
                    not (entry.is_symlink() or entry.is_file(follow_symlinks=False))
                    or _unwanted(child, self._excluded)
                    or (included is not None and child not in included)
                ):
                    return False
        except OSError:
            return False  # copying file by file decides what to do about it
        if info.st_mode & stat.S_IRWXU != stat.S_IRWXU:
            self._restricted.add(relative)
        return True

    def _make_writable(self, cloned: Path) -> None:
        """A clone keeps the modes, and a read-only directory cannot be emptied."""
        for relative in sorted(self._restricted):  # parents first
            if relative.is_relative_to(cloned):
                target = self._dst / relative
                try:
                    target.chmod(stat.S_IMODE(target.lstat().st_mode) | stat.S_IRWXU)
                except FileNotFoundError:
                    pass  # not cloned


def _copy(
    src: Path, dst: Path, path: Path, cloner: _DirectoryCloner, excluded: _Exclusions | None
) -> None:
    relative = path.relative_to(src)
    if _unwanted(relative, excluded):
        return
    target = dst / relative
    _refuse_outside(src, dst, relative)
    if path.is_dir() and not path.is_symlink():
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            return
        if cloner.clone(relative):
            return
        # With exclusions, a directory appears only as the parent of a copied file,
        # so that an excluded one is not left behind empty.
        if excluded is None:
            target.mkdir(parents=True, exist_ok=True)
        for child in sorted(path.iterdir()):
            _copy(src, dst, child, cloner, excluded)
    elif not (target.exists() or target.is_symlink()):
        target.parent.mkdir(parents=True, exist_ok=True)
        if path.is_symlink() or not _clone_file(path, target):
            _copy_with_copy2(path, target)
        log.debug("copied %s", relative)


def copy_files(src: Path, dst: Path, config: Config) -> None:
    paths = [match for pattern in config.copy for match in sorted(src.glob(pattern))]
    try:
        excluded = _Exclusions(src, config.exclude) if config.exclude else None
        included_files = _included_files(src)
        cloner = _DirectoryCloner(src, dst, excluded)
        for path in paths:
            if not cloner.covers_match(path.relative_to(src)):
                _copy(src, dst, path, cloner, excluded)
        included = frozenset(path.relative_to(src) for path in included_files)
        for path in included_files:
            relative = path.relative_to(src)
            if cloner.covers(relative):
                continue
            # The highest directory that can be cloned, from the top down.
            if not any(cloner.clone(d, included) for d in reversed(relative.parents[:-1])):
                _copy(src, dst, path, cloner, excluded)
    except OSError as e:
        raise WtshError(f"copy failed: {e}") from e


def _group_alive(pgid: int) -> bool:
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _group_gone(process: subprocess.Popen, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while True:
        process.poll()  # reap the leader, or the group stays visible as a zombie
        if not _group_alive(process.pid):
            return True
        if time.monotonic() >= deadline:
            return False
        time.sleep(0.02)


def _stop_group(process: subprocess.Popen) -> None:
    """Stop the whole process group of a setup command, then reap its leader."""
    with uninterrupted():
        for signum in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(process.pid, signum)
            except (ProcessLookupError, PermissionError):
                # PermissionError: macOS answers EPERM when every member left is a
                # zombie that is still being torn down, so there is nothing to stop.
                break
            if _group_gone(process, _GRACE_SECONDS):
                break
        process.wait()


def _wait_resuming(process: subprocess.Popen) -> int:
    """Wait for the leader of a group that holds the terminal, undoing Ctrl-Z.

    Nobody else would continue a stopped group, and the terminal would stay with it.
    SIGCONT is repeated for a while after a stop: a member such as `less` handles SIGTSTP
    and stops itself only later, which waitpid cannot see. It is not repeated forever,
    so that programs reacting to SIGCONT are not disturbed for the rest of the command.
    SIGTTIN and SIGTTOU are left alone: continuing would only repeat them.
    """
    resend_until = None
    while True:
        if resend_until is not None and time.monotonic() >= resend_until:
            resend_until = None
        flags = os.WUNTRACED if resend_until is None else os.WUNTRACED | os.WNOHANG
        pid, status = os.waitpid(process.pid, flags)
        if pid == 0:  # nothing new about the leader
            time.sleep(_RESEND_INTERVAL)
        elif not os.WIFSTOPPED(status):
            process.returncode = os.waitstatus_to_exitcode(status)
            return process.returncode
        elif os.WSTOPSIG(status) in (signal.SIGTSTP, signal.SIGSTOP):
            resend_until = time.monotonic() + _RESEND_SECONDS
        else:
            resend_until = None
        if resend_until is not None:
            try:
                os.killpg(process.pid, signal.SIGCONT)
            except (ProcessLookupError, PermissionError):
                pass  # it died in the meantime; the next waitpid reports it


def _run_in_group(command: str, cwd: Path, env: Mapping[str, str]) -> int:
    """Run `sh -c command` in its own process group, in the foreground of the terminal."""
    saved = save_terminal()

    def enter_group() -> None:
        # preexec_fn is used on purpose: the terminal must be handed over in the
        # child before exec, or the command could read from it as a background group.
        os.setpgid(0, 0)
        if saved is not None:
            previous = signal.signal(signal.SIGTTOU, signal.SIG_IGN)
            os.tcsetpgrp(saved[0], os.getpgrp())
            signal.signal(signal.SIGTTOU, previous)

    process = None
    try:
        process = subprocess.Popen(
            ["sh", "-c", command], cwd=cwd, env=dict(env), preexec_fn=enter_group
        )
        # Without the terminal, stopping and continuing is left to whoever controls the job.
        code = process.wait() if saved is None else _wait_resuming(process)
        if code in (-signal.SIGINT, 128 + signal.SIGINT):
            # Ctrl-C reached the command's group, not wtsh (the command may exit 130 itself).
            _stop_group(process)
            raise KeyboardInterrupt
        return code
    except BaseException:
        if process is not None:
            _stop_group(process)
        raise
    finally:
        restore_terminal(saved)


def run_setup(dst: Path, commands: Sequence[str], env: Mapping[str, str]) -> None:
    for command in commands:
        log.info("running setup command: %s", command)
        code = _run_in_group(command, dst, env)
        if code != 0:
            raise WtshError(f"setup command failed with status {code}: {command}")


def run_hooks(kind: str, dst: Path, commands: Sequence[str], env: Mapping[str, str]) -> None:
    """Run the `before`, `after` or `teardown` commands in order in `dst`.

    Unlike setup, a failure is only a warning: the first failing command ends the list.
    """
    with interruptible():
        for command in commands:
            log.info("running %s command: %s", kind, command)
            try:
                code = _run_in_group(command, dst, env)
            except OSError as e:  # for example the command removed its own worktree
                log.warning("cannot run %s command: %s: %s", kind, command, e)
                return
            if code != 0:
                log.warning("%s command failed with status %d: %s", kind, code, command)
                return


def child_env(
    base: Mapping[str, str], *, name: str | None, path: Path, root: Path, branch: str | None
) -> dict[str, str]:
    # WTSH_LOG_LEVEL stays, so that a nested wtsh logs the same way.
    env = {
        k: v
        for k, v in without_git_local_vars(base).items()
        if not k.startswith("WTSH_") or k == LOG_LEVEL_VAR
    }
    values = {"WTSH_NAME": name, "WTSH_PATH": path, "WTSH_ROOT": root, "WTSH_BRANCH": branch}
    env.update({k: str(v) for k, v in values.items() if v is not None})
    return env
