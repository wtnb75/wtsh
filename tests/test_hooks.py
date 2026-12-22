"""`before`, `after` and `teardown` in `.wtsh.toml` run around the command."""

import json
import signal
import subprocess

import pytest
from conftest import WTSH, git, wait_for, wtsh

from wtsh.git import discover
from wtsh.state import Store
from wtsh.workspace import RunOptions, prepare


@pytest.fixture
def hook_log(tmp_path, monkeypatch):
    """A file the hooks append to; its path reaches them through the environment."""
    path = tmp_path / "hook.log"
    monkeypatch.setenv("HOOK_LOG", str(path))
    return path


def configure(repo, **keys):
    lines = [f"{key} = {json.dumps(value)}" for key, value in keys.items()]
    (repo / ".wtsh.toml").write_text("\n".join(lines) + "\n")


def lines(path):
    return path.read_text().splitlines() if path.exists() else []


def test_before_runs_at_every_run_in_the_worktree_root_with_the_environment(repo, hook_log):
    show = 'echo "before $WTSH_NAME $WTSH_BRANCH $(pwd) $WTSH_PATH $WTSH_ROOT" >> "$HOOK_LOG"'
    configure(repo, setup=['echo setup >> "$HOOK_LOG"'], before=[show])
    commit = "git commit -q --allow-empty -m c"  # keeps the branch, so the next run resumes
    assert wtsh(repo, "run", "-n", "a", "--", "sh", "-c", commit).returncode == 0
    assert wtsh(repo, "run", "-n", "a", "--", "sh", "-c", commit).returncode == 0
    path = repo / ".wtsh" / "a"
    before = f"before a wtsh/a {path} {path} {repo}"
    assert lines(hook_log) == ["setup", before, "setup", before]


def test_before_runs_again_when_a_kept_worktree_is_resumed(repo, hook_log):
    configure(repo, setup=['echo setup >> "$HOOK_LOG"'], before=['echo before >> "$HOOK_LOG"'])
    assert wtsh(repo, "run", "-n", "a", "--", "touch", "dirty").returncode == 0  # kept: dirty
    assert (repo / ".wtsh" / "a" / "dirty").exists()
    assert wtsh(repo, "run", "-n", "a", "--", "true").returncode == 0  # resumes, no setup
    assert lines(hook_log) == ["setup", "before", "before"]


def test_a_failing_before_warns_and_the_command_still_runs(repo, hook_log):
    configure(repo, before=["exit 3"])
    result = wtsh(repo, "run", "-n", "a", "--", "echo", "ran")
    assert (result.returncode, result.stdout) == (0, "ran\n")
    assert "WARNING" in result.stderr
    assert "before command failed with status 3" in result.stderr


def test_after_runs_after_the_command_with_its_exit_code(repo, hook_log):
    configure(repo, after=['echo "after $WTSH_EXIT_CODE $(pwd)" >> "$HOOK_LOG"'])
    result = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "exit 4")
    assert result.returncode == 4
    assert lines(hook_log) == [f"after 4 {repo / '.wtsh' / 'a'}"]


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_after_runs_when_wtsh_is_terminated(repo, tmp_path, hook_log, signum):
    configure(repo, after=['echo "after $WTSH_EXIT_CODE" >> "$HOOK_LOG"'])
    ready = tmp_path / "ready"
    process = subprocess.Popen(
        [*WTSH, "run", "-n", "a", "--", "sh", "-c", f"touch '{ready}'; sleep 30"],
        cwd=repo,
        stdin=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        wait_for(ready.exists)
        process.send_signal(signum)  # forwarded to the command, wtsh itself lives on
        assert process.wait(timeout=20) == 128 + signum
    finally:
        if process.poll() is None:
            process.kill()
    assert lines(hook_log) == [f"after {128 + signum}"]


def test_a_failing_after_keeps_the_exit_code_of_the_command(repo, hook_log):
    configure(repo, after=["exit 9"])
    result = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "exit 5")
    assert result.returncode == 5
    assert "after command failed with status 9" in result.stderr


def test_changes_made_by_after_keep_the_worktree(repo, hook_log):
    configure(repo, after=["echo x > made-by-after"])
    assert wtsh(repo, "run", "-n", "a", "--", "true").returncode == 0
    assert (repo / ".wtsh" / "a" / "made-by-after").exists()


def test_teardown_runs_just_before_the_worktree_is_removed(repo, hook_log):
    configure(
        repo,
        after=['echo after >> "$HOOK_LOG"'],
        teardown=['echo "teardown $(pwd) $(test -d "$WTSH_PATH" && echo present)" >> "$HOOK_LOG"'],
    )
    assert wtsh(repo, "run", "-n", "a", "--", "true").returncode == 0
    path = repo / ".wtsh" / "a"
    assert lines(hook_log) == ["after", f"teardown {path} present"]
    assert not path.exists()


def test_a_failing_teardown_warns_and_the_worktree_is_removed(repo, hook_log):
    configure(repo, teardown=["exit 1"])
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    assert result.returncode == 0
    assert "teardown command failed with status 1" in result.stderr
    assert not (repo / ".wtsh" / "a").exists()


def test_teardown_does_not_run_when_the_worktree_is_kept(repo, hook_log):
    configure(repo, teardown=['echo teardown >> "$HOOK_LOG"'])
    assert wtsh(repo, "run", "-n", "a", "--", "touch", "dirty").returncode == 0
    assert (repo / ".wtsh" / "a" / "dirty").exists()
    assert lines(hook_log) == []


def test_teardown_runs_when_remove_deletes_a_worktree(repo, hook_log):
    configure(repo, teardown=['echo "teardown $WTSH_NAME" >> "$HOOK_LOG"'])
    assert wtsh(repo, "run", "-n", "a", "--", "touch", "dirty").returncode == 0
    assert wtsh(repo, "remove", "a").returncode == 125  # uncommitted work, no terminal
    assert lines(hook_log) == []
    assert wtsh(repo, "remove", "-f", "a").returncode == 0
    assert lines(hook_log) == ["teardown a"]
    assert not (repo / ".wtsh" / "a").exists()


def test_teardown_does_not_run_for_a_record_without_a_directory(repo, hook_log):
    commit = "git commit -q --allow-empty -m c"
    assert wtsh(repo, "run", "-n", "a", "--", "sh", "-c", commit).returncode == 0
    assert not (repo / ".wtsh" / "a").exists()  # branch-only: the record is left
    configure(repo, teardown=['echo teardown >> "$HOOK_LOG"'])  # only now, not for the run above
    assert wtsh(repo, "remove", "a").returncode == 0
    assert lines(hook_log) == []


def test_teardown_does_not_run_for_a_broken_worktree(repo, hook_log):
    store = Store(discover(repo))
    ws = prepare(discover(repo), store, RunOptions(name="o"))
    ws.lock.close()
    marker = discover(repo).common_dir / "worktrees" / ws.path.name / "wtsh-name"
    marker.unlink()
    store.delete("o")
    configure(repo, teardown=['echo teardown >> "$HOOK_LOG"'])
    assert wtsh(repo, "remove", "o").returncode == 0
    assert not ws.path.exists()
    assert lines(hook_log) == []


def test_w_runs_neither_before_nor_after(repo, tmp_path, hook_log):
    git(repo, "worktree", "add", "-b", "other", str(tmp_path / "other"))
    configure(repo, before=['echo before >> "$HOOK_LOG"'], after=['echo after >> "$HOOK_LOG"'])
    result = wtsh(repo, "run", "-w", str(tmp_path / "other"), "--", "true")
    assert result.returncode == 0
    assert lines(hook_log) == []


def test_w_still_does_not_read_the_config(repo, tmp_path):
    git(repo, "worktree", "add", "-b", "other", str(tmp_path / "other"))
    (repo / ".wtsh.toml").write_text("this is not toml\n")
    assert wtsh(repo, "run", "-w", str(tmp_path / "other"), "--", "true").returncode == 0


@pytest.mark.parametrize("key", ["before", "after", "teardown"])
def test_a_hook_that_is_not_an_array_is_a_config_error_before_anything_is_created(repo, key):
    (repo / ".wtsh.toml").write_text(f'{key} = "true"\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    assert result.returncode == 125
    assert f"{key} must be an array of strings" in result.stderr
    assert not (repo / ".wtsh").exists()
