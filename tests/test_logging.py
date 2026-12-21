import json
import logging
import subprocess
import sys

import pytest
from test_cli_run import wtsh

from wtsh.logs import level_for, setup_logging


def lines(result):
    return result.stderr.splitlines()


def test_default_shows_location_branch_and_setup_command(repo):
    (repo / ".wtsh.toml").write_text('setup = ["true"]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    err = lines(result)
    path = repo / ".wtsh" / "a"
    assert f"INFO wtsh.workspace: worktree {path} on branch wtsh/a" in err
    assert "INFO wtsh.config: running setup command: true" in err
    assert not any(line.startswith("DEBUG") for line in err)


def test_verbose_shows_git_calls(repo):
    result = wtsh(repo, "run", "-v", "-n", "a", "--", "true")
    assert any(line.startswith("DEBUG wtsh.git: git worktree add") for line in lines(result))


def test_quiet_hides_info_and_qq_hides_warnings(repo):
    (repo / "f").write_text("x")
    cmd = ("sh", "-c", "echo changed > new; git add new; git commit -qm c")
    result = wtsh(repo, "run", "-n", "a", "--", *cmd)
    assert any(line.startswith("INFO") for line in lines(result))
    result = wtsh(repo, "run", "-q", "-n", "b", "--", *cmd)
    assert lines(result) and all(line.startswith("WARNING") for line in lines(result))
    result = wtsh(repo, "run", "-qq", "-n", "c", "--", *cmd)
    assert result.stderr == ""


def test_list_and_remove_accept_the_options(repo):
    wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "git commit -q --allow-empty -m c")
    listed = wtsh(repo, "list", "-qq", "--format", "json")
    assert listed.returncode == 0
    assert [e["name"] for e in json.loads(listed.stdout)] == ["a"]
    assert listed.stderr == ""
    assert "DEBUG" in wtsh(repo, "list", "-v").stderr
    removed = wtsh(repo, "remove", "-v", "-D", "a")
    assert removed.returncode == 0
    assert "DEBUG wtsh.git" in removed.stderr


def test_list_table_is_on_stdout_at_any_level(repo):
    wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "git commit -q --allow-empty -m c")
    assert wtsh(repo, "list", "-qq").stdout.split()[:4] == ["NAME", "BRANCH", "STATE", "PATH"]


def run_with_env(repo, level, *args):
    import os

    env = {**os.environ, "WTSH_LOG_LEVEL": level}
    return subprocess.run(
        [sys.executable, "-m", "wtsh", *args],
        cwd=repo,
        env=env,
        capture_output=True,
        text=True,
        stdin=subprocess.DEVNULL,
    )


def test_env_sets_level_and_option_wins(repo):
    result = run_with_env(repo, "debug", "run", "-n", "a", "--", "true")
    assert "DEBUG wtsh.git" in result.stderr
    result = run_with_env(repo, "debug", "run", "-q", "-n", "b", "--", "true")
    assert result.stderr == ""
    result = run_with_env(repo, "error", "run", "-v", "-n", "c", "--", "true")
    assert "DEBUG wtsh.git" in result.stderr


def test_invalid_env_warns_and_continues_at_info(repo):
    result = run_with_env(repo, "loud", "run", "-n", "a", "--", "sh", "-c", "exit 3")
    assert result.returncode == 3
    err = lines(result)
    assert err[0].startswith("WARNING wtsh.logs: ignoring WTSH_LOG_LEVEL='loud'")
    assert any(line.startswith("INFO wtsh.workspace: worktree") for line in err)
    assert not any(line.startswith("DEBUG") for line in err)


def test_env_level_reaches_child_and_nested_wtsh(repo):
    result = run_with_env(
        repo, "warning", "run", "-n", "a", "--", "sh", "-c", "echo $WTSH_LOG_LEVEL"
    )
    assert result.stdout == "warning\n"
    # -v of the outer run is not inherited
    result = run_with_env(
        repo, "warning", "run", "-v", "-n", "b", "--", "sh", "-c", "echo $WTSH_LOG_LEVEL"
    )
    assert result.stdout == "warning\n"


def test_qq_keeps_prompt_and_child_output(repo):
    import os
    import pty

    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(repo)
        os.execv(
            sys.executable,
            [
                sys.executable,
                "-m",
                "wtsh",
                "run",
                "-qq",
                "-n",
                "a",
                "--",
                "sh",
                "-c",
                "echo out; echo err >&2; echo x > dirty",
            ],
        )
    chunks = []
    import select

    answered = False
    while True:
        ready, _, _ = select.select([fd], [], [], 20)
        if not ready:
            break
        try:
            data = os.read(fd, 4096)
        except OSError:
            break
        if not data:
            break
        chunks.append(data)
        if b"[y/N]" in b"".join(chunks) and not answered:
            os.write(fd, b"y\n")
            answered = True
    os.waitpid(pid, 0)
    text = b"".join(chunks).decode(errors="replace")
    assert "has uncommitted work. Delete it? [y/N]" in text
    assert "out" in text and "err" in text
    assert "INFO" not in text and "WARNING" not in text


@pytest.mark.parametrize(
    "verbosity, environ, level",
    [
        (0, {}, logging.INFO),
        (1, {}, logging.DEBUG),
        (5, {}, logging.DEBUG),
        (-1, {}, logging.WARNING),
        (-2, {}, logging.ERROR),
        (-9, {}, logging.ERROR),
        (0, {"WTSH_LOG_LEVEL": "Warning"}, logging.WARNING),
        (1, {"WTSH_LOG_LEVEL": "error"}, logging.DEBUG),
        (0, {"WTSH_LOG_LEVEL": ""}, logging.INFO),
    ],
)
def test_level_for(verbosity, environ, level):
    assert level_for(verbosity, environ) == (level, None)


def test_level_for_invalid_env():
    level, problem = level_for(0, {"WTSH_LOG_LEVEL": "x"})
    assert level == logging.INFO
    assert "WTSH_LOG_LEVEL" in problem


def test_setup_logging_replaces_handler():
    setup_logging(0, {})
    setup_logging(0, {})
    assert len(logging.getLogger("wtsh").handlers) == 1
