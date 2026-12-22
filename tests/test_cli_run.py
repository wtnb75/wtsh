import subprocess
import sys

import pytest
from conftest import git, run_on_pty, wtsh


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


def test_prompt_on_pty(repo):
    output, _ = run_on_pty(
        repo, ["run", "-n", "a", "--", "sh", "-c", "stty raw; touch f"], {b"[y/N]": b"y\n"}
    )
    assert b"[y/N]" in output
    assert not (repo / ".wtsh" / "a").exists()


def test_prompt_after_child_killed_holding_tty(repo):
    script = (
        "import os, signal; signal.signal(signal.SIGTTOU, signal.SIG_IGN); os.setpgid(0, 0); "
        "os.tcsetpgrp(0, os.getpgrp()); open('f', 'w').close(); os.kill(os.getpid(), 9)"
    )
    output, _ = run_on_pty(
        repo, ["run", "-n", "a", "--", sys.executable, "-c", script], {b"[y/N]": b"n\n"}
    )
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
    (repo / "sub").mkdir()
    (repo / "sub" / "a").write_text("secret")
    (repo / ".wtsh.toml").write_text('copy = ["**/a"]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "cat", "sub/a")
    assert result.returncode == 0
    assert result.stdout == "secret"
