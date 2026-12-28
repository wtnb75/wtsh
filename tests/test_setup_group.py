"""Setup commands run in their own process group, which is stopped as a whole."""

import os
import signal
import subprocess
import sys
import time

import pytest
from conftest import run_on_pty, wtsh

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
    """Run wtsh with a setup command on a terminal; a `str` trigger is a marker file."""
    (repo / ".wtsh.toml").write_text(f'setup = ["""{setup}"""]\n')
    steps = {(tmp_path / t).exists if isinstance(t, str) else t: v for t, v in steps.items()}
    env = {**os.environ, "WTSH_LOG_LEVEL": "WARNING"}
    return run_on_pty(repo, ["run", "-n", "a", "--", "true"], steps, timeout=timeout, env=env)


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


def waits_for_ctrl_z(tmp_path):
    """A script that goes on only after it was stopped and continued."""
    return (
        f"trap \"touch '{tmp_path}/resumed'\" CONT; touch '{tmp_path}/running'; "
        f"while [ ! -e '{tmp_path}/resumed' ]; do sleep 0.05; done"
    )


@pytest.mark.parametrize("kind", ["setup", "before", "after", "teardown"])
def test_ctrl_z_does_not_stop_setup_or_hooks(repo, tmp_path, kind):
    script = f"{waits_for_ctrl_z(tmp_path)}; touch '{tmp_path}/finished'"
    (repo / ".wtsh.toml").write_text(f'{kind} = ["""{script}"""]\n')
    _, code = run_on_pty(
        repo,
        ["run", "-n", "a", "--", "touch", str(tmp_path / "ran")],
        {(tmp_path / "running").exists: b"\x1a"},
    )
    assert code == 0
    assert (tmp_path / "finished").exists()
    assert (tmp_path / "ran").exists()


@pytest.mark.parametrize("kind", ["setup", "before", "after", "teardown"])
def test_ctrl_c_after_ctrl_z_still_interrupts(repo, tmp_path, kind):
    script = f"{waits_for_ctrl_z(tmp_path)}; touch '{tmp_path}/waiting'; sleep 30"
    (repo / ".wtsh.toml").write_text(f'{kind} = ["""{script}"""]\n')
    _, code = run_on_pty(
        repo,
        ["run", "-n", "a", "--", "true"],
        {(tmp_path / "running").exists: b"\x1a", (tmp_path / "waiting").exists: b"\x03"},
    )
    assert code == 130
    if kind == "setup":
        assert_rolled_back(repo)


SLOW_STOPPER = """
import os, pathlib, signal, sys, time

marks = pathlib.Path(sys.argv[1])
resumed = False


def on_cont(signum, frame):
    global resumed
    signal.signal(signal.SIGCONT, signal.SIG_DFL)  # stop only once
    time.sleep(0.3)  # like a pager restoring the screen before it stops
    os.kill(os.getpid(), signal.SIGSTOP)
    resumed = True


# Do not rely on Ctrl-Z reaching this process: the SIGCONT that wtsh sends as soon as `sh`
# stops discards a SIGTSTP that is still pending, so the handler might never run.
signal.signal(signal.SIGTSTP, signal.SIG_IGN)
signal.signal(signal.SIGCONT, on_cont)
(marks / "running").touch()
while not resumed:
    time.sleep(0.05)
(marks / "waiting").touch()
if sys.argv[2:]:
    time.sleep(30)
"""


def slow_stopper(tmp_path, *args):
    """A command line for a child of `sh` that stops itself after `sh` was already continued."""
    script = tmp_path / "slow_stopper.py"
    script.write_text(SLOW_STOPPER)
    return " ".join([f"'{sys.executable}'", f"'{script}'", f"'{tmp_path}'", *args])


def test_ctrl_z_resumes_a_child_that_stops_itself_later(repo, tmp_path):
    _, code = run_with_script(
        repo,
        tmp_path,
        f"{slow_stopper(tmp_path)}; touch '{tmp_path}/finished'",  # keeps sh as the leader
        {"running": b"\x1a"},
        timeout=20,
    )
    assert code == 0
    assert (tmp_path / "finished").exists()


def test_ctrl_c_after_a_late_stop_still_interrupts(repo, tmp_path):
    _, code = run_with_script(
        repo,
        tmp_path,
        f"{slow_stopper(tmp_path, 'wait')}; true",
        {"running": b"\x1a", "waiting": b"\x03"},
        timeout=20,
    )
    assert code == 130
    assert_rolled_back(repo)


def test_run_with_script_fails_with_output_when_the_deadline_passes(repo, tmp_path):
    with pytest.raises(pytest.fail.Exception, match=r"timed out.*never-made.*seen-text"):
        run_with_script(repo, tmp_path, "echo seen-text; sleep 5", {"never-made": b"x"}, timeout=2)
