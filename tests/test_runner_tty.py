import os
import pty
import sys
import time
from pathlib import Path

from wtsh.runner import run_child


def test_background_run_does_not_take_the_terminal(tmp_path):
    report = tmp_path / "report"
    pid, fd = pty.fork()
    if pid == 0:
        # Session leader in the foreground, standing in for the user's shell.
        background = os.fork()
        if background == 0:
            os.setpgid(0, 0)
            sys.stdin = open(0, closefd=False)  # pytest replaced it
            run_child(["true"], Path(tmp_path), os.environ)
            report.write_text(str(os.tcgetpgrp(0) == os.getpgrp()))
            os._exit(0)
        os.waitpid(background, 0)
        os._exit(0)
    deadline = time.monotonic() + 20
    while not report.exists() and time.monotonic() < deadline:
        time.sleep(0.05)
    os.waitpid(pid, 0)
    os.close(fd)
    assert report.read_text() == "False"
