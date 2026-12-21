"""SIGINT and SIGQUIT reach the child when no terminal does it."""

import os
import pty
import signal
import subprocess
import time

import pytest
from test_cli_run import WTSH

# The child counts every signal it gets and leaves a moment for a second one.
SCRIPT = (
    "trap 'echo INT >> got' INT; trap 'echo QUIT >> got' QUIT; "
    "touch ready; sleep 5 & wait; sleep 1 & wait"
)


def wait_for(condition):
    deadline = time.monotonic() + 20
    while not condition():
        assert time.monotonic() < deadline, "timed out"
        time.sleep(0.02)


def wtsh_args(repo):
    return [*WTSH, "run", "-n", "a", "--", "sh", "-c", f"cd '{repo}' && {SCRIPT}"]


@pytest.mark.parametrize("signum, name", [(signal.SIGINT, "INT"), (signal.SIGQUIT, "QUIT")])
def test_signal_without_a_terminal_reaches_the_child(repo, signum, name):
    process = subprocess.Popen(
        wtsh_args(repo),
        cwd=repo,
        stdin=subprocess.DEVNULL,
        start_new_session=True,
        # A test runner may ignore SIGINT; wtsh must not inherit that.
        preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
    )
    try:
        wait_for((repo / "ready").exists)
        process.send_signal(signum)  # to wtsh only, not to its group
        process.wait(timeout=20)
    finally:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
    assert (repo / "got").read_text() == f"{name}\n"


def test_ctrl_c_on_a_terminal_reaches_the_child_once(repo):
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execv(WTSH[0], wtsh_args(repo))
    try:
        wait_for((repo / "ready").exists)
        os.write(fd, b"\x03")
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline:
            done, _ = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            try:
                os.read(fd, 1024)  # keep the terminal drained
            except OSError:
                pass
            time.sleep(0.02)
        else:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            pytest.fail("wtsh did not finish")
    finally:
        os.close(fd)
    assert (repo / "got").read_text() == "INT\n"
