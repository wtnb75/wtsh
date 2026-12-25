import subprocess
import sys
from pathlib import Path

import pytest
from conftest import git, run_on_pty, wtsh


def test_run_passes_exit_code_and_env(repo):
    result = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "echo $WTSH_NAME; pwd; exit 4")
    assert result.returncode == 4
    assert result.stdout.splitlines() == ["a", str(repo / ".wtsh" / "a")]
    assert not [line for line in result.stderr.splitlines() if line.startswith("wtsh:")]
    assert not (repo / ".wtsh" / "a").exists()


def shell_script(tmp_path, body):
    path = tmp_path / "mysh"
    path.write_text(f"#!/bin/sh\n{body}\n")
    path.chmod(0o755)
    return path


@pytest.mark.parametrize("args", [["run", "-n", "a"], ["run", "-n", "a", "--"]])
def test_run_without_command_starts_shell(repo, tmp_path, monkeypatch, args):
    script = shell_script(tmp_path, 'echo "$WTSH_NAME"; pwd; exit 7')
    monkeypatch.setenv("SHELL", str(script))
    result = wtsh(repo, *args)
    path = repo / ".wtsh" / "a"
    assert result.returncode == 7
    assert result.stdout.splitlines() == ["a", str(path)]
    assert f"wtsh: a {path}" in result.stderr.splitlines()
    assert not path.exists()


def test_run_with_separator_only_starts_shell(repo, tmp_path, monkeypatch):
    script = shell_script(tmp_path, 'echo "$WTSH_NAME"; echo "$WTSH_PATH"; exit 3')
    monkeypatch.setenv("SHELL", str(script))
    result = wtsh(repo, "run", "--")
    assert result.returncode == 3
    name, path = result.stdout.splitlines()
    assert f"wtsh: {name} {path}" in result.stderr.splitlines()
    assert not Path(path).exists()


def test_run_without_command_falls_back_to_sh(repo, monkeypatch):
    monkeypatch.delenv("SHELL", raising=False)
    result = wtsh(repo, "run", "-n", "a")
    path = repo / ".wtsh" / "a"
    assert result.returncode == 0
    assert f"wtsh: a {path}" in result.stderr.splitlines()
    assert not path.exists()


def test_run_shell_gets_hooks_and_env(repo, tmp_path, monkeypatch):
    hook_log = tmp_path / "hook.log"
    monkeypatch.setenv("HOOK_LOG", str(hook_log))
    (repo / ".wtsh.toml").write_text(
        'before = [\'echo "before $WTSH_NAME" >> "$HOOK_LOG"\']\n'
        'after = [\'echo "after $WTSH_EXIT_CODE" >> "$HOOK_LOG"\']\n'
    )
    script = shell_script(
        tmp_path, 'echo "$WTSH_NAME $WTSH_BRANCH $WTSH_PATH" >> "$HOOK_LOG"; exit 5'
    )
    monkeypatch.setenv("SHELL", str(script))
    result = wtsh(repo, "run", "-n", "a")
    path = repo / ".wtsh" / "a"
    assert result.returncode == 5
    assert hook_log.read_text().splitlines() == ["before a", f"a wtsh/a {path}", "after 5"]
    assert not path.exists()


def test_run_shell_with_w_prints_path_only(repo, tmp_path, monkeypatch):
    other = (tmp_path / "other").resolve()
    git(repo, "worktree", "add", "-b", "other", str(other))
    script = shell_script(tmp_path, "exit 2")
    monkeypatch.setenv("SHELL", str(script))
    result = wtsh(repo, "run", "-w", str(other))
    assert result.returncode == 2
    assert f"wtsh: {other}" in result.stderr.splitlines()
    assert other.exists()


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


@pytest.mark.parametrize("args", [["run", "true"], ["run", "--bogus", "--", "true"], []])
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
