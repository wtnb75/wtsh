import subprocess

import pytest
from conftest import commit, git

from wtsh.errors import WtshError
from wtsh.git import (
    GIT_LOCAL_VARS,
    creates_commit,
    current_branch,
    discover,
    has_unreachable_commits,
    in_progress,
    is_ancestor,
    is_dirty,
    list_worktrees,
    unsaved_work,
    was_renamed_from,
    without_git_local_vars,
)
from wtsh.git import git as wtsh_git


def test_discover_from_linked_worktree(repo, tmp_path):
    git(repo, "worktree", "add", "-b", "x", str(tmp_path / "wt"))
    found = discover(tmp_path / "wt")
    assert found.toplevel == (tmp_path / "wt").resolve()
    assert found.main_worktree == repo
    assert found.common_dir == repo / ".git"


def test_discover_ignores_git_env(repo, monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_DIR", str(tmp_path / "nowhere"))
    assert discover(repo).toplevel == repo


@pytest.mark.parametrize("setup", [None, ["init", "--bare"], ["init"]])
def test_discover_rejects_unusable(tmp_path, setup):
    if setup:
        git(tmp_path, *setup)
    with pytest.raises(WtshError):
        discover(tmp_path)


def test_discover_bare_message(tmp_path):
    git(tmp_path, "init", "--bare")
    with pytest.raises(WtshError, match="bare repositories are not supported"):
        discover(tmp_path)


def test_list_worktrees(repo, tmp_path):
    git(repo, "worktree", "add", "--detach", str(tmp_path / "a b"))
    main, other = list_worktrees(repo)
    assert (main.path, main.branch) == (repo, "main")
    assert (other.path.name, other.branch, other.locked) == ("a b", None, False)
    assert current_branch(repo) == "main"
    assert current_branch(other.path) is None


def test_untracked_is_dirty_even_if_hidden_by_config(repo):
    git(repo, "config", "status.showUntrackedFiles", "no")
    assert not is_dirty(repo)
    (repo / "new").write_text("x")
    assert is_dirty(repo)


def test_in_progress(repo):
    assert not in_progress(repo)
    (repo / ".git" / "MERGE_HEAD").write_text(git(repo, "rev-parse", "HEAD") + "\n")
    assert in_progress(repo)


def test_detached_commit_is_unreachable(repo):
    git(repo, "switch", "--detach")
    assert not has_unreachable_commits(repo)
    commit(repo, "a")
    assert has_unreachable_commits(repo)


@pytest.mark.parametrize(
    "subject",
    [
        "commit: msg",
        "commit (merge): msg",
        "commit (cherry-pick): msg",
        "cherry-pick: msg",
        "revert: msg",
        "am: msg",
        "merge topic: Merge made by the 'ort' strategy.",
        "pull: Merge made by the 'ort' strategy.",
        "pull --no-rebase /x (y): z main: Merge made by the 'ort' strategy.",
        "pull --no-rebase . x(pick): Merge made by the 'ort' strategy.",
        "pull --no-rebase . (pick): Merge made by the 'ort' strategy.",
        "pull . (start): In-index merge",
    ],
)
def test_creates_commit(subject):
    assert creates_commit(subject)


@pytest.mark.parametrize(
    "subject",
    [
        "commit (amend): msg",
        "rebase (pick): msg",
        "rebase (finish): returning to refs/heads/main",
        "pull --rebase (pick): msg",
        "pull -r origin main (start): checkout 1234",
        "pull https://host/repo main (pick): msg",
        "pull --rebase=merges (merge): msg",
        "checkout: moving from main to 1234",
        "reset: moving to HEAD~1",
    ],
)
def test_does_not_create_commit(subject):
    assert not creates_commit(subject)


def test_is_ancestor(repo):
    git(repo, "branch", "old")
    commit(repo, "a")
    assert is_ancestor(repo, "old", "main")
    assert not is_ancestor(repo, "main", "old")


def test_was_renamed_from_follows_chain(repo):
    git(repo, "branch", "a")
    git(repo, "branch", "-m", "a", "b")
    git(repo, "branch", "-m", "b", "c")
    assert was_renamed_from(repo, "c", "a")
    assert not was_renamed_from(repo, "main", "a")


def test_git_local_vars_match_git_list():
    out = subprocess.run(
        ["git", "rev-parse", "--local-env-vars"], capture_output=True, text=True, check=True
    ).stdout.split()
    assert set(GIT_LOCAL_VARS) == set(out) - {"GIT_CONFIG_PARAMETERS", "GIT_CONFIG_COUNT"}


def test_without_git_local_vars_drops_only_local_vars():
    env = {"GIT_DIR": "/x", "GIT_CONFIG_COUNT": "1", "PATH": "/bin"}
    assert without_git_local_vars(env) == {"GIT_CONFIG_COUNT": "1", "PATH": "/bin"}
    assert "GIT_DIR" in env  # the input is not modified


def test_unsaved_work(repo):
    assert unsaved_work(repo) == ([], False)
    (repo / "new").write_text("x")
    assert unsaved_work(repo) == ([], True)
    (repo / "new").unlink()
    git(repo, "switch", "--detach")
    commit(repo, "a")
    lost, dirty = unsaved_work(repo)
    assert len(lost) == 1 and not dirty
    (repo / ".git" / "MERGE_HEAD").write_text(git(repo, "rev-parse", "HEAD") + "\n")
    assert unsaved_work(repo)[1]


def test_git_keeps_user_config_params(repo, monkeypatch):
    monkeypatch.setenv("GIT_CONFIG_COUNT", "1")
    monkeypatch.setenv("GIT_CONFIG_KEY_0", "wtsh.probe")
    monkeypatch.setenv("GIT_CONFIG_VALUE_0", "yes")
    assert wtsh_git(repo, "config", "--get", "wtsh.probe").stdout.strip() == "yes"


def test_git_drops_object_directory(repo, monkeypatch, tmp_path):
    monkeypatch.setenv("GIT_OBJECT_DIRECTORY", str(tmp_path / "nowhere"))
    monkeypatch.setenv("GIT_PREFIX", "sub/")
    assert wtsh_git(repo, "rev-parse", "--show-toplevel").stdout.strip() == str(repo)
    assert wtsh_git(repo, "rev-parse", "--show-prefix").stdout.strip() == ""
