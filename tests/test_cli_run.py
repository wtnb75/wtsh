import os
import pty
import select
import subprocess
import sys
import time

import pytest
from conftest import git

WTSH = [sys.executable, "-m", "wtsh"]


def wtsh(cwd, *args, timeout=None):
    return subprocess.run(
        [*WTSH, *args],
        cwd=cwd,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
        timeout=timeout,
    )


def test_run_passes_exit_code_and_env(repo):
    result = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "echo $WTSH_NAME; pwd; exit 4")
    assert result.returncode == 4
    assert result.stdout.splitlines() == ["a", str(repo / ".wtsh" / "a")]
    assert not (repo / ".wtsh" / "a").exists()


def test_run_starts_in_the_same_subdirectory(repo):
    (repo / "sub").mkdir()
    (repo / "sub" / "f").write_text("f")
    git(repo, "add", "sub")
    git(repo, "commit", "-m", "sub")
    result = wtsh(repo / "sub", "run", "-n", "a", "--", "pwd")
    assert result.stdout.strip() == str(repo / ".wtsh" / "a" / "sub")


def test_arguments_after_separator_are_passed_through(repo):
    result = wtsh(repo, "run", "--", "echo", "-n", "--", "x")
    assert result.stdout == "-- x"


@pytest.mark.parametrize("command, code", [("no-such-cmd", 127), ("/", 125)])
def test_unrunnable_command_cleans_up(repo, command, code):
    assert wtsh(repo, "run", "-n", "a", "--", command).returncode == code
    assert not (repo / ".wtsh" / "a").exists()


@pytest.mark.parametrize(
    "args", [["run"], ["run", "true"], ["run", "--"], ["run", "--bogus", "--", "true"], []]
)
def test_usage_errors_return_125(repo, args):
    result = wtsh(repo, *args)
    assert result.returncode == 125
    assert result.stderr.startswith("ERROR wtsh.cli: ")


def test_outside_repo_returns_125(tmp_path):
    result = wtsh(tmp_path, "run", "--", "true")
    assert result.returncode == 125
    assert "not inside" in result.stderr


def run_on_pty(cwd, args, answer, before_answer=None):
    """Run wtsh on a terminal, answer its prompt, and return everything it printed."""
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(cwd)
        os.execv(sys.executable, [*WTSH, *args])
    output, answered = b"", False
    deadline = time.monotonic() + 20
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
        if not answered and b"[y/N]" in output:
            if before_answer:
                before_answer()
            os.write(fd, answer)
            answered = True
    else:
        os.kill(pid, 9)
    os.waitpid(pid, 0)
    os.close(fd)
    return output


def test_prompt_on_pty(repo):
    output = run_on_pty(repo, ["run", "-n", "a", "--", "sh", "-c", "stty raw; touch f"], b"y\n")
    assert b"[y/N]" in output
    assert not (repo / ".wtsh" / "a").exists()


def test_prompt_after_child_killed_holding_tty(repo):
    script = (
        "import os, signal; signal.signal(signal.SIGTTOU, signal.SIG_IGN); os.setpgid(0, 0); "
        "os.tcsetpgrp(0, os.getpgrp()); open('f', 'w').close(); os.kill(os.getpid(), 9)"
    )
    output = run_on_pty(repo, ["run", "-n", "a", "--", sys.executable, "-c", script], b"n\n")
    assert b"[y/N]" in output
    assert (repo / ".wtsh" / "a" / "f").exists()


def test_invalid_glob_creates_nothing_and_errors_125(repo):
    (repo / ".wtsh.toml").write_text('copy = ["**a"]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    assert result.returncode == 125
    assert "**a" in result.stderr
    assert "ERROR wtsh.cli:" in result.stderr
    assert not (repo / ".wtsh" / "a").exists()
    check = subprocess.run(
        ["git", "show-ref", "--verify", "--quiet", "refs/heads/wtsh/a"], cwd=repo
    )
    assert check.returncode != 0


def test_double_star_as_whole_element_copies(repo):
    (repo / ".env").write_text("secret")
    git(repo, "add", ".env")
    git(repo, "commit", "-m", "env")
    (repo / ".wtsh.toml").write_text('copy = ["**/a"]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    assert result.returncode == 0
    assert not (repo / ".wtsh" / "a").exists()
