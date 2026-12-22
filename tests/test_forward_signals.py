"""SIGINT and SIGQUIT reach the child when no terminal does it."""

import os
import signal
import subprocess

import pytest
from conftest import WTSH, run_on_pty, wait_for

# The child counts every signal it gets and leaves a moment for a second one.
SCRIPT = (
    "trap 'echo INT >> got' INT; trap 'echo QUIT >> got' QUIT; "
    "touch ready; sleep 5 & wait; sleep 1 & wait"
)


def wtsh_args(repo):
    return ["run", "-n", "a", "--", "sh", "-c", f"cd '{repo}' && {SCRIPT}"]


@pytest.mark.parametrize("signum, name", [(signal.SIGINT, "INT"), (signal.SIGQUIT, "QUIT")])
def test_signal_without_a_terminal_reaches_the_child(repo, signum, name):
    process = subprocess.Popen(
        [*WTSH, *wtsh_args(repo)],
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
    run_on_pty(repo, wtsh_args(repo), {(repo / "ready").exists: b"\x03"})
    assert (repo / "got").read_text() == "INT\n"
