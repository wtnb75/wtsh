import os
import signal
import subprocess

from test_cli_run import WTSH

from wtsh.git import branch_exists, discover, list_worktrees
from wtsh.state import Store


def test_cleanup_goes_on_when_stderr_cannot_be_written(repo):
    # The terminal is gone: stderr is a pipe whose reader has been closed.
    read_end, write_end = os.pipe()
    os.close(read_end)
    command = f"kill -{signal.SIGHUP.value} $PPID; sleep 1"
    try:
        proc = subprocess.run(
            [*WTSH, "run", "-n", "a", "--", "sh", "-c", command],
            cwd=repo,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=write_end,
            timeout=30,
        )
    finally:
        os.close(write_end)
    assert proc.returncode == 128 + signal.SIGHUP.value
    assert not (repo / ".wtsh" / "a").exists()
    assert not branch_exists(repo, "wtsh/a")
    assert Store(discover(repo)).load("a") is None
    assert len(list_worktrees(repo)) == 1


def test_prompt_interrupted_with_a_dead_terminal_answers_no(monkeypatch):
    import sys

    from wtsh import cleanup

    class DeadStderr:
        """Accepts the prompt, then the terminal goes away."""

        dead = False

        def isatty(self):
            return True

        def write(self, text):
            if self.dead:
                raise OSError(5, "Input/output error")

        def flush(self):
            pass

    class Stdin:
        def isatty(self):
            return True

        def fileno(self):
            return 0

        def readline(self):
            sys.stderr.dead = True
            raise KeyboardInterrupt

    monkeypatch.setattr(sys, "stdin", Stdin())
    monkeypatch.setattr(sys, "stderr", DeadStderr())
    monkeypatch.setattr(cleanup.termios, "tcflush", lambda fd, how: None)
    prompt = cleanup.terminal_prompt()
    assert prompt is not None
    assert prompt("x") is False
