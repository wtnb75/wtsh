import subprocess
import sys

import pytest
from conftest import DETACHED_OPERATIONS, commit, git, make_detached_and_return

from wtsh.cleanup import cleanup
from wtsh.git import branch_exists, discover
from wtsh.state import Store
from wtsh.workspace import RunOptions, prepare


@pytest.fixture
def store(repo):
    return Store(discover(repo))


def start(repo, store, **opts):
    return prepare(discover(repo), store, RunOptions(**(opts or {"name": "a"})))


def finish(repo, store, ws, answer=None):
    asked = []

    def prompt(message):
        asked.append(message)
        return answer

    cleanup(discover(repo), store, ws, None if answer is None else prompt)
    return asked


def test_clean_removes_worktree_and_branch(repo, store):
    ws = start(repo, store)
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert not branch_exists(repo, "wtsh/a")
    assert store.load("a") is None
    assert not store.is_running("a")


def test_commits_keep_branch(repo, store, caplog):
    ws = start(repo, store)
    commit(ws.path, "work")
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert branch_exists(repo, "wtsh/a")
    assert store.load("a")
    assert "wtsh run -n a" in caplog.text


@pytest.mark.parametrize("answer", [None, False])
def test_dirty_is_kept_without_yes(repo, store, answer):
    ws = start(repo, store)
    (ws.path / "f").write_text("x")
    finish(repo, store, ws, answer)
    assert (ws.path / "f").exists()


def test_dirty_yes_removes_but_keeps_committed_branch(repo, store):
    ws = start(repo, store)
    commit(ws.path, "work")
    (ws.path / "f").write_text("x")
    assert len(finish(repo, store, ws, True)) == 1
    assert not ws.path.exists()
    assert branch_exists(repo, "wtsh/a")


def test_detached_commit_is_kept(repo, store):
    ws = start(repo, store)
    git(ws.path, "switch", "--detach")
    commit(ws.path, "work")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()


def detach_commit_and_return(ws):
    branch = git(ws.path, "symbolic-ref", "--short", "HEAD")
    git(ws.path, "switch", "--detach")
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "switch", branch)
    return lost


def test_detached_commit_then_branch_is_kept_with_hash(repo, store, caplog):
    ws = start(repo, store)
    lost = detach_commit_and_return(ws)
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


def test_kept_worktree_is_removed_once_commit_is_reachable(repo, store):
    ws = start(repo, store)
    lost = detach_commit_and_return(ws)
    finish(repo, store, ws)
    assert ws.path.exists()
    git(ws.path, "branch", "saved", lost)
    finish(repo, store, start(repo, store))
    assert not ws.path.exists()


def test_amend_on_branch_is_cleaned_up(repo, store, caplog):
    ws = start(repo, store)
    commit(ws.path, "work")
    git(ws.path, "commit", "--amend", "-m", "again")
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert "detached" not in caplog.text


@pytest.mark.parametrize("how", DETACHED_OPERATIONS)
def test_detached_operation_is_kept_with_hash(repo, store, caplog, tmp_path, how):
    ws = start(repo, store)
    lost = make_detached_and_return(ws.path, how, tmp_path)
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


@pytest.mark.parametrize("command", [("rebase",), ("pull", "--rebase", ".")])
def test_rebase_on_branch_is_cleaned_up(repo, store, caplog, command):
    ws = start(repo, store)
    commit(ws.path, "work")
    before = git(ws.path, "rev-parse", "HEAD")
    commit(repo, "upstream")
    git(ws.path, *command, "main")
    assert git(ws.path, "rev-parse", "HEAD") != before
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert "detached" not in caplog.text


def test_rebase_in_progress_asks(repo, store):
    ws = start(repo, store)
    admin = git(ws.path, "rev-parse", "--absolute-git-dir")
    head = git(ws.path, "rev-parse", "HEAD")
    with open(f"{admin}/MERGE_HEAD", "w") as f:
        f.write(head + "\n")
    assert len(finish(repo, store, ws, False)) == 1
    assert ws.path.exists()


def test_renamed_branch_is_deleted_when_unused(repo, store):
    ws = start(repo, store)
    git(ws.path, "branch", "-m", "renamed")
    finish(repo, store, ws)
    assert not branch_exists(repo, "renamed")
    assert store.load("a") is None


def test_switched_branch_survives(repo, store):
    ws = start(repo, store)
    git(ws.path, "switch", "-c", "other")
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert branch_exists(repo, "other")
    assert not branch_exists(repo, "wtsh/a")


def test_existing_branch_is_never_deleted(repo, store):
    git(repo, "branch", "feature")
    ws = start(repo, store, branch="feature")
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert branch_exists(repo, "feature")


def test_other_session_blocks_cleanup(repo, store):
    first, second = start(repo, store), start(repo, store)
    finish(repo, store, first)
    assert first.path.exists()
    finish(repo, store, second)
    assert not second.path.exists()


def test_locked_worktree_is_kept(repo, store, caplog):
    ws = start(repo, store)
    git(repo, "worktree", "lock", str(ws.path))
    finish(repo, store, ws)
    assert ws.path.exists()
    assert branch_exists(repo, "wtsh/a")
    assert "locked" in caplog.text


def test_w_never_removes(repo, store):
    first = start(repo, store)
    first.lock.close()
    ws = start(repo, store, worktree=str(first.path))
    finish(repo, store, ws)
    assert ws.path.exists()
    assert not store.is_running("a")


@pytest.mark.parametrize(
    "create",
    [
        ("branch", "worktrees/a/HEAD", "main"),
        ("push", ".", "main:refs/heads/HEAD"),
        ("update-ref", "refs/heads/HEAD", "main"),
    ],
)
def test_detached_commit_is_kept_despite_a_branch_named_like_head(repo, store, caplog, create):
    ws = start(repo, store)
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "switch", "wtsh/a")
    git(ws.path, *create)
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


def test_detached_commit_is_kept_despite_a_symbolic_branch_to_head(repo, store, caplog):
    ws = start(repo, store)
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    # Still detached at exit and without a reflog of its own, the symbolic branch leads to the
    # HEAD reflog.
    git(ws.path, "switch", "--detach", "main")
    git(ws.path, "-c", "core.logAllRefUpdates=false", "symbolic-ref", "refs/heads/alias", "HEAD")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


@pytest.mark.parametrize("name", ["x(abort)", "x(pick)", "(pick)"])
def test_merge_pulled_from_a_parenthesized_branch_is_kept(repo, store, caplog, name):
    ws = start(repo, store)
    git(repo, "switch", "-c", name)
    commit(repo, "theirs")
    git(repo, "switch", "main")
    commit(ws.path, "ours")
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    git(ws.path, "pull", "--no-rebase", "--no-edit", ".", name)
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "switch", "wtsh/a")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


@pytest.mark.parametrize("command", ["switch", "checkout"])
def test_commit_after_detach_by_branch_name_is_kept(repo, store, caplog, command):
    ws = start(repo, store)
    git(ws.path, command, "--detach", "main")
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "switch", "wtsh/a")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert branch_exists(repo, "wtsh/a")
    assert lost in caplog.text


def test_reset_on_branch_is_cleaned_up(repo, store, caplog):
    ws = start(repo, store)
    commit(ws.path, "work")
    git(ws.path, "reset", "--hard", "main")
    finish(repo, store, ws)
    assert not ws.path.exists()
    assert "detached" not in caplog.text


@pytest.mark.parametrize("command", [("rebase",), ("pull", "--rebase", ".")])
def test_conflict_commit_in_branch_rebase_is_kept(repo, store, caplog, command):
    ws = start(repo, store)
    # The conflict is on the first of two commits, so the resolved commit is never a branch tip.
    (ws.path / "f").write_text("ours")
    git(ws.path, "add", "f")
    git(ws.path, "commit", "-m", "ours")
    commit(ws.path, "second")
    commit(repo, "f")
    with pytest.raises(subprocess.CalledProcessError):
        git(ws.path, *command, "main")
    (ws.path / "f").write_text("resolved")
    git(ws.path, "add", "f")
    git(ws.path, "commit", "-m", "resolved")
    resolved = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "-c", "core.editor=true", "rebase", "--continue")
    git(ws.path, "reset", "--hard", "main")
    assert not git(repo, "for-each-ref", "--contains", resolved)
    assert resolved not in git(repo, "log", "-g", "--format=%H", "wtsh/a")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert resolved in caplog.text


def conflicting_commits(repo, ws):
    """Two commits on the branch, the first of which conflicts with main."""
    (ws.path / "f").write_text("ours")
    git(ws.path, "add", "f")
    git(ws.path, "commit", "-m", "ours")
    commit(ws.path, "second")
    commit(repo, "f")


def resolve_and_commit(ws):
    (ws.path / "f").write_text("resolved")
    git(ws.path, "add", "f")
    git(ws.path, "commit", "-m", "resolved")
    return git(ws.path, "rev-parse", "HEAD")


def test_commit_in_rebase_of_a_deleted_branch_is_kept(repo, store, caplog):
    ws = start(repo, store)
    conflicting_commits(repo, ws)
    git(ws.path, "switch", "-c", "tmp")
    with pytest.raises(subprocess.CalledProcessError):
        git(ws.path, "rebase", "main")
    lost = resolve_and_commit(ws)
    git(ws.path, "-c", "core.editor=true", "rebase", "--continue")
    git(ws.path, "switch", "wtsh/a")
    git(ws.path, "branch", "-D", "tmp")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


@pytest.mark.parametrize("abandon", ["reset", "checkout"])
def test_commit_abandoned_during_branch_rebase_is_kept(repo, store, caplog, abandon):
    ws = start(repo, store)
    conflicting_commits(repo, ws)
    git(ws.path, "switch", "--detach", "HEAD")
    with pytest.raises(subprocess.CalledProcessError):
        git(ws.path, "rebase", "main", "wtsh/a")
    stop = resolve_and_commit(ws)
    commit(ws.path, "extra")
    lost = git(ws.path, "rev-parse", "HEAD")
    if abandon == "reset":
        git(ws.path, "reset", "--hard", "HEAD^")
    else:
        git(ws.path, "checkout", "--detach", stop)
    git(ws.path, "-c", "core.editor=true", "rebase", "--continue")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


def test_commit_detached_by_hash_is_kept_after_rebase(repo, store, caplog):
    ws = start(repo, store)
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    commit(repo, "upstream")
    git(ws.path, "rebase", "main")
    assert git(ws.path, "rev-parse", "HEAD") != lost
    git(ws.path, "switch", "wtsh/a")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


def test_detached_commit_survives_a_later_branch_rebase(repo, store, caplog):
    ws = start(repo, store)
    commit(ws.path, "work")
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    commit(repo, "upstream")
    git(ws.path, "rebase", "main")
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "switch", "wtsh/a")
    git(ws.path, "rebase", "main")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


@pytest.mark.parametrize("end", ["abort", "continue"])
def test_commit_after_detach_during_rebase_is_kept(repo, store, caplog, tmp_path, end):
    ws = start(repo, store)
    commit(ws.path, "a1")
    commit(ws.path, "a2")
    commit(repo, "upstream")
    editor = tmp_path / "editor.py"
    editor.write_text(
        "import pathlib, sys\n"
        "p = pathlib.Path(sys.argv[1])\n"
        "p.write_text(p.read_text().replace('pick', 'edit', 1))\n"
    )
    git(ws.path, "-c", f"sequence.editor={sys.executable} {editor}", "rebase", "-i", "main")
    stop = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "checkout", "--detach", git(repo, "rev-parse", "main"))
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "checkout", "--detach", stop)
    git(ws.path, "rebase", f"--{end}")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


def test_commit_discarded_by_rebase_abort_is_kept(repo, store, caplog):
    ws = start(repo, store)
    (ws.path / "f").write_text("ours")
    git(ws.path, "add", "f")
    git(ws.path, "commit", "-m", "ours")
    commit(repo, "f")
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    with pytest.raises(subprocess.CalledProcessError):
        git(ws.path, "rebase", "main", "wtsh/a")
    (ws.path / "f").write_text("resolved")
    git(ws.path, "add", "f")
    git(ws.path, "commit", "-m", "resolved")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "rebase", "--abort")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text


@pytest.mark.parametrize("how", [("merge", "--ff-only"), ("reset", "--hard")])
def test_detached_commit_reset_away_from_branch_is_kept(repo, store, caplog, how):
    ws = start(repo, store)
    git(ws.path, "switch", "--detach", git(ws.path, "rev-parse", "HEAD"))
    commit(ws.path, "lost")
    lost = git(ws.path, "rev-parse", "HEAD")
    git(ws.path, "switch", "wtsh/a")
    git(ws.path, *how, lost)
    git(ws.path, "reset", "--hard", "main")
    assert finish(repo, store, ws, True) == []
    assert ws.path.exists()
    assert lost in caplog.text
