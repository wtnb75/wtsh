"""Setup commands run in their own process group, which is stopped as a whole."""

import os
import pty
import select
import signal
import subprocess
import sys
import time

import pytest
from test_cli_run import WTSH, wtsh

from wtsh.config import _stop_group
from wtsh.git import branch_exists, discover, list_worktrees
from wtsh.state import Store


def alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def assert_rolled_back(repo):
    assert not (repo / ".wtsh" / "a").exists()
    assert not branch_exists(repo, "wtsh/a")
    assert Store(discover(repo)).load("a") is None
    assert len(list_worktrees(repo)) == 1


def assert_gone(pid: int):
    deadline = time.monotonic() + 10
    while alive(pid) and time.monotonic() < deadline:
        time.sleep(0.05)
    assert not alive(pid)


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_signal_stops_grandchildren(repo, tmp_path, signum):
    pidfile = tmp_path / "pid"
    script = f"sleep 30 & echo $! > '{pidfile}'; kill -{signum.value} $PPID; wait"
    (repo / ".wtsh.toml").write_text(f'setup = ["""{script}"""]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true", timeout=60)
    assert result.returncode == 128 + signum
    assert_gone(int(pidfile.read_text()))
    assert_rolled_back(repo)


def test_grandchild_ignoring_sigterm_is_killed(repo, tmp_path):
    pidfile = tmp_path / "pid"
    script = (
        f'sh -c \'trap "" TERM HUP; echo $$ > "{pidfile}"; while :; do sleep 1; done\' & '
        f"while [ ! -s '{pidfile}' ]; do sleep 0.05; done; kill -TERM $PPID; wait"
    )
    (repo / ".wtsh.toml").write_text(f'setup = ["""{script}"""]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true", timeout=60)
    assert result.returncode == 143
    assert_gone(int(pidfile.read_text()))
    assert_rolled_back(repo)


def test_stop_group_tolerates_eperm_from_killpg(monkeypatch):
    """macOS answers EPERM when the group is only zombies being torn down; that is not an error."""
    process = subprocess.Popen(["sleep", "30"], start_new_session=True)
    real_killpg = os.killpg

    def killpg_with_eperm(pgid, signum):
        real_killpg(pgid, signum)  # the signal is delivered, the answer is still EPERM
        raise PermissionError(1, "Operation not permitted")

    monkeypatch.setattr(os, "killpg", killpg_with_eperm)
    _stop_group(process)
    assert process.poll() is not None


def run_with_script(repo, tmp_path, setup, steps):
    """Run wtsh on a terminal; `steps` maps a text it printed to the bytes to send."""
    (repo / ".wtsh.toml").write_text(f'setup = ["""{setup}"""]\n')
    # The setup command is logged at INFO, and the terminal carries stderr too: its text
    # would match a marker before the command runs. Keep INFO out of this terminal.
    env = {**os.environ, "WTSH_LOG_LEVEL": "WARNING"}
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execve(sys.executable, [*WTSH, "run", "-n", "a", "--", "true"], env)
    output, pending = b"", dict(steps)
    deadline = time.monotonic() + 30
    while time.monotonic() < deadline:
        if not select.select([fd], [], [], 0.1)[0]:
            continue
        try:
            chunk = os.read(fd, 1024)
        except OSError:
            break
        if not chunk:
            break
        output += chunk
        for text in list(pending):
            if text in output:
                os.write(fd, pending.pop(text))
    else:
        os.kill(pid, 9)
    _, status = os.waitpid(pid, 0)
    os.close(fd)
    return output, os.waitstatus_to_exitcode(status)


def test_setup_reads_the_terminal_and_gives_it_back(repo, tmp_path):
    output, _ = run_with_script(
        repo,
        tmp_path,
        "echo ready-to-read; read x; echo $x > got",
        {b"ready-to-read": b"hello\n", b"[y/N]": b"n\n"},
    )
    assert b"[y/N]" in output  # the prompt needs the terminal back in wtsh
    assert (repo / ".wtsh" / "a" / "got").read_text() == "hello\n"


def test_ctrl_c_during_setup_rolls_back(repo, tmp_path):
    _, code = run_with_script(
        repo, tmp_path, "echo ready-to-stop; sleep 30", {b"ready-to-stop": b"\x03"}
    )
    assert code == 130
    assert_rolled_back(repo)


def test_ctrl_c_handled_by_setup_with_status_130_still_means_interrupt(repo, tmp_path):
    _, code = run_with_script(
        repo,
        tmp_path,
        "trap 'exit 130' INT; echo ready-to-stop; sleep 30 & wait",
        {b"ready-to-stop": b"\x03"},
    )
    assert code == 130
    assert_rolled_back(repo)
