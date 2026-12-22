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


def run_with_script(repo, tmp_path, setup, steps, timeout=60):
    """Run wtsh on a terminal and send input once it is ready for it.

    `steps` maps a trigger to the bytes to send. A `str` trigger is the name of a marker file in
    `tmp_path` that the setup command creates: it proves the setup is really running, whatever
    the speed of the machine. A `bytes` trigger is a text wtsh itself prints (its own prompt,
    which comes after the setup is over, so no setup command can mark it).
    If the deadline passes, wtsh is killed and the test fails with the output seen so far.
    """
    (repo / ".wtsh.toml").write_text(f'setup = ["""{setup}"""]\n')
    env = {**os.environ, "WTSH_LOG_LEVEL": "WARNING"}
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execve(sys.executable, [*WTSH, "run", "-n", "a", "--", "true"], env)
    output, pending = b"", dict(steps)
    timed_out = False
    deadline = time.monotonic() + timeout
    while True:
        for trigger in list(pending):
            if isinstance(trigger, str):
                ready = (tmp_path / trigger).exists()
            else:
                ready = trigger in output
            if ready:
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


def test_setup_reads_the_terminal_and_gives_it_back(repo, tmp_path):
    output, _ = run_with_script(
        repo,
        tmp_path,
        f"touch '{tmp_path}/reading'; read x; echo $x > got",
        {"reading": b"hello\n", b"[y/N]": b"n\n"},
    )
    assert b"[y/N]" in output  # the prompt needs the terminal back in wtsh
    assert (repo / ".wtsh" / "a" / "got").read_text() == "hello\n"


def test_ctrl_c_during_setup_rolls_back(repo, tmp_path):
    _, code = run_with_script(
        repo, tmp_path, f"touch '{tmp_path}/running'; sleep 30", {"running": b"\x03"}
    )
    assert code == 130
    assert_rolled_back(repo)


def test_ctrl_c_handled_by_setup_with_status_130_still_means_interrupt(repo, tmp_path):
    _, code = run_with_script(
        repo,
        tmp_path,
        f"trap 'exit 130' INT; touch '{tmp_path}/running'; sleep 30 & wait",
        {"running": b"\x03"},
    )
    assert code == 130
    assert_rolled_back(repo)


def test_run_with_script_fails_with_output_when_the_deadline_passes(repo, tmp_path):
    with pytest.raises(pytest.fail.Exception, match=r"timed out.*never-made.*seen-text"):
        run_with_script(repo, tmp_path, "echo seen-text; sleep 5", {"never-made": b"x"}, timeout=2)
