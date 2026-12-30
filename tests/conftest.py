import contextlib
import os
import pty
import select
import signal
import subprocess
import sys
import time
from pathlib import Path

import pytest

WTSH = [sys.executable, "-m", "wtsh"]
LOOP_SECONDS = 120  # upper bound for wait loops in tests


def kill_pidfile(pidfile: Path) -> None:
    """SIGKILL the process group recorded in `pidfile`; missing, empty or stale files are fine."""
    try:
        text = pidfile.read_text().strip()
    except FileNotFoundError:
        return
    if not text:
        return
    try:
        os.killpg(int(text), signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        pass


@contextlib.contextmanager
def cleanup_processes(*pidfiles: Path):
    """Kill the process groups in `pidfiles` on exit, even when the body raises."""
    try:
        yield
    finally:
        for pidfile in pidfiles:
            kill_pidfile(pidfile)


def git(cwd: Path, *args: str) -> str:
    result = subprocess.run(["git", *args], cwd=cwd, capture_output=True, text=True, check=True)
    return result.stdout.strip()


def commit(path: Path, name: str) -> None:
    (path / name).write_text(name)
    git(path, "add", name)
    git(path, "commit", "-m", name)


def wtsh(cwd, *args, timeout=None):
    return subprocess.run(
        [*WTSH, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )


def wait_for(condition, timeout=20):
    deadline = time.monotonic() + timeout
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def run_on_pty(cwd, args, steps=None, *, timeout=20, env=None, before_send=None):
    """Run wtsh on a terminal, send input at the right moments, and return (output, exit code).

    `steps` maps a trigger to the bytes to send once it holds. A `bytes` trigger is a text that
    wtsh prints (its own prompt, for example). A callable trigger is a condition on the outside
    world, such as `(tmp_path / "marker").exists`, which proves a command is really running
    whatever the speed of the machine. Each step is sent once. `before_send` runs just before
    the first input is sent.
    If the deadline passes, wtsh is killed and the test fails with the output seen so far.
    """
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execve(sys.executable, [*WTSH, *args], env if env is not None else os.environ)
    output, pending = b"", dict(steps or {})
    first_send = True
    timed_out = False
    deadline = time.monotonic() + timeout
    while True:
        for trigger in list(pending):
            ready = trigger() if callable(trigger) else trigger in output
            if ready:
                if first_send and before_send:
                    before_send()
                first_send = False
                os.write(fd, pending.pop(trigger))
        if time.monotonic() >= deadline:
            timed_out = True
            os.kill(pid, signal.SIGKILL)
            break
        if not select.select([fd], [], [], 0.1)[0]:
            continue
        try:
            chunk = os.read(fd, 1024)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
    _, status = os.waitpid(pid, 0)
    os.close(fd)
    if timed_out:
        pytest.fail(
            f"wtsh timed out and was killed; still waiting for {list(pending)!r}; "
            f"output so far: {output!r}"
        )
    return output, os.waitstatus_to_exitcode(status)


DETACHED_OPERATIONS = (
    "cherry-pick",
    "revert",
    "merge",
    "am",
    "pull",
    "merge-conflict",
    "cherry-pick-conflict",
)


def make_detached_and_return(path: Path, how: str, tmp_path: Path) -> str:
    """Create a commit with `how` on a detached HEAD, switch back, and return its hash.

    Everything the operation starts from stays on a branch, so only the new commit is lost.
    """
    branch = git(path, "symbolic-ref", "--short", "HEAD")
    git(path, "switch", "-c", "source")
    commit(path, "f")
    git(path, "switch", "-c", "base", branch)
    if how.endswith("-conflict"):
        (path / "f").write_text("base")
        git(path, "add", "f")
        git(path, "commit", "-m", "base")
    else:
        commit(path, "g")
    git(path, "switch", branch)
    git(path, "switch", "--detach", git(path, "rev-parse", "base"))

    if how in ("merge-conflict", "cherry-pick-conflict"):
        with pytest.raises(subprocess.CalledProcessError):
            git(path, how.removesuffix("-conflict"), "source")
        (path / "f").write_text("resolved")
        git(path, "add", "f")
        git(path, "commit", "--no-edit")
    elif how == "cherry-pick":
        git(path, "cherry-pick", "source")
    elif how == "revert":
        git(path, "revert", "--no-edit", "HEAD")
    elif how == "merge":
        git(path, "merge", "--no-ff", "--no-edit", "source")
    elif how == "am":
        patch = tmp_path / "source.patch"
        patch.write_text(git(path, "format-patch", "-1", "source", "--stdout") + "\n")
        git(path, "am", str(patch))
    elif how == "pull":
        git(path, "pull", "--no-rebase", "--no-ff", "--no-edit", ".", "source")
    else:
        raise ValueError(how)

    lost = git(path, "rev-parse", "HEAD")
    git(path, "switch", branch)
    return lost


@pytest.fixture(autouse=True)
def isolated_env(monkeypatch):
    for key in list(os.environ):
        if key.startswith(("WTSH_", "GIT_")):
            monkeypatch.delenv(key)
    monkeypatch.setenv("GIT_CONFIG_GLOBAL", os.devnull)
    monkeypatch.setenv("GIT_CONFIG_SYSTEM", os.devnull)
    # The user's global ignore file (~/.config/git/ignore) must not affect the tests.
    monkeypatch.setenv("XDG_CONFIG_HOME", os.devnull)
    for role in ("AUTHOR", "COMMITTER"):
        monkeypatch.setenv(f"GIT_{role}_NAME", "t")
        monkeypatch.setenv(f"GIT_{role}_EMAIL", "t@example.com")


@pytest.fixture
def repo(tmp_path) -> Path:
    path = tmp_path.resolve() / "repo"
    path.mkdir()
    git(path, "init", "-b", "main")
    commit(path, "README")
    return path
