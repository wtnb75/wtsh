import json
import os

import pytest
from conftest import DETACHED_OPERATIONS, commit, git, make_detached_and_return

from wtsh.cli import main
from wtsh.errors import WtshError
from wtsh.git import branch_exists, discover
from wtsh.manage import list_entries, remove
from wtsh.state import Store
from wtsh.workspace import RunOptions, prepare


@pytest.fixture
def store(repo):
    return Store(discover(repo))


def make(repo, store, name, running=False, **opts):
    ws = prepare(discover(repo), store, RunOptions(name=name, **opts))
    if not running:
        ws.lock.close()
    return ws


def rm(repo, store, *names, force=False, delete_branch=False, answer=None):
    prompt = None if answer is None else lambda message: answer
    return remove(
        discover(repo), store, names, force=force, delete_branch=delete_branch, prompt=prompt
    )


def states(repo, store):
    return {e.name: e.state for e in list_entries(discover(repo), store)}


def test_states(repo, store):
    make(repo, store, "clean")
    running = make(repo, store, "running", running=True)
    (make(repo, store, "dirty").path / "f").write_text("x")
    commit(make(repo, store, "committed").path, "work")
    git(repo, "worktree", "remove", str(make(repo, store, "branchonly").path))
    git(repo, "worktree", "remove", str(make(repo, store, "missing").path))
    git(repo, "branch", "-D", "wtsh/missing")
    assert states(repo, store) == {
        "branchonly": "branch-only",
        "clean": "clean",
        "committed": "committed",
        "dirty": "dirty",
        "missing": "missing",
        "running": "running",
    }
    running.lock.close()


def test_list_survives_deleted_directory(repo, store, tmp_path):
    os.rename(make(repo, store, "a").path, tmp_path / "away")
    assert states(repo, store) == {"a": "branch-only"}


def test_list_output(repo, store, capsys, monkeypatch):
    monkeypatch.chdir(repo)
    assert main(["list"]) == 0
    assert capsys.readouterr().out.split() == ["NAME", "BRANCH", "STATE", "PATH"]
    ws = make(repo, store, "a")
    assert main(["list"]) == 0
    assert capsys.readouterr().out.splitlines()[1].split() == ["a", "wtsh/a", "clean", str(ws.path)]


def test_list_output_json(repo, store, capsys, monkeypatch):
    monkeypatch.chdir(repo)
    assert main(["list", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == []
    ws = make(repo, store, "a")
    assert main(["list", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {
            "name": "a",
            "branch": "wtsh/a",
            "state": "clean",
            "path": str(ws.path),
        }
    ]


def test_list_output_json_null_path(repo, store, capsys, monkeypatch, tmp_path):
    monkeypatch.chdir(repo)
    os.rename(make(repo, store, "a").path, tmp_path / "away")
    assert main(["list", "--format", "json"]) == 0
    assert json.loads(capsys.readouterr().out) == [
        {"name": "a", "branch": "wtsh/a", "state": "branch-only", "path": None}
    ]
    assert main(["list"]) == 0
    assert capsys.readouterr().out.splitlines()[1].split() == ["a", "wtsh/a", "branch-only", "-"]


def test_remove_clean(repo, store):
    ws = make(repo, store, "a")
    assert rm(repo, store, "a")
    assert not ws.path.exists()
    assert not branch_exists(repo, "wtsh/a")
    assert states(repo, store) == {}


def test_remove_keeps_committed_branch(repo, store):
    commit(make(repo, store, "a").path, "work")
    assert rm(repo, store, "a")
    assert states(repo, store) == {"a": "branch-only"}


def test_remove_D_deletes_owned_branch_only(repo, store):
    git(repo, "branch", "feature")
    commit(make(repo, store, "a").path, "work")
    make(repo, store, "f", branch="feature")
    assert rm(repo, store, "a", "f", delete_branch=True)
    assert not branch_exists(repo, "wtsh/a")
    assert branch_exists(repo, "feature")


def test_remove_branch_only_record(repo, store, caplog):
    commit(make(repo, store, "a").path, "work")
    rm(repo, store, "a")
    assert rm(repo, store, "a")
    assert branch_exists(repo, "wtsh/a")
    assert store.load("a") is None
    assert "-b wtsh/a" in caplog.text


def test_remove_dirty_needs_force_without_tty(repo, store):
    ws = make(repo, store, "a")
    (ws.path / "f").write_text("x")
    assert not rm(repo, store, "a")
    assert not rm(repo, store, "a", answer=False)
    assert ws.path.exists()
    assert rm(repo, store, "a", force=True)
    assert not ws.path.exists()


def test_remove_running_fails_even_with_force(repo, store):
    ws = make(repo, store, "a", running=True)
    assert not rm(repo, store, "a", force=True)
    assert ws.path.exists()
    ws.lock.close()


def test_remove_continues_after_unknown_name(repo, store):
    ws = make(repo, store, "a")
    assert not rm(repo, store, "nope", "../x", "a")
    assert not ws.path.exists()


def test_remove_detached_commit_needs_force(repo, store):
    ws = make(repo, store, "a")
    git(ws.path, "switch", "--detach")
    commit(ws.path, "work")
    assert not rm(repo, store, "a", answer=True)
    assert ws.path.exists()
    assert rm(repo, store, "a", force=True)


def test_remove_commit_made_detached_needs_force(repo, store):
    ws = make(repo, store, "a")
    branch = git(ws.path, "symbolic-ref", "--short", "HEAD")
    git(ws.path, "switch", "--detach")
    commit(ws.path, "work")
    git(ws.path, "switch", branch)
    assert not rm(repo, store, "a", answer=True)
    assert ws.path.exists()
    assert rm(repo, store, "a", force=True)


@pytest.mark.parametrize("how", DETACHED_OPERATIONS)
def test_remove_detached_operation_needs_force(repo, store, tmp_path, how):
    ws = make(repo, store, "a")
    make_detached_and_return(ws.path, how, tmp_path)
    assert not rm(repo, store, "a", answer=True)
    assert ws.path.exists()
    assert rm(repo, store, "a", force=True)


def test_remove_from_cli_returns_125_on_failure(repo, monkeypatch):
    monkeypatch.chdir(repo)
    assert main(["remove", "nope"]) == 125


def _orphan(repo, store, name, record=False):
    """Leave a worktree as wtsh killed between `git worktree add` and writing the marker."""
    ws = make(repo, store, name)
    marker = discover(repo).common_dir / "worktrees" / ws.path.name / "wtsh-name"
    marker.unlink()
    if not record:
        store.delete(name)
    return ws.path


@pytest.mark.parametrize("record", [False, True])
def test_unmarked_worktree_is_broken_and_removable(repo, store, record):
    path = _orphan(repo, store, "o", record=record)
    assert states(repo, store) == {"o": "broken"}
    assert rm(repo, store, "o") is True
    assert not path.exists()
    assert states(repo, store) == {}
    assert branch_exists(repo, "wtsh/o") is (not record)


def test_broken_run_points_to_remove(repo, store):
    _orphan(repo, store, "o")
    with pytest.raises(WtshError, match="wtsh remove o"):
        make(repo, store, "o")


def test_broken_remove_deletes_branch_with_D(repo, store):
    _orphan(repo, store, "o")
    assert rm(repo, store, "o", delete_branch=True) is True
    assert not branch_exists(repo, "wtsh/o")
    make(repo, store, "o")  # the name can be used again
