import os
import shutil

import pytest
from conftest import commit, git, wtsh

from wtsh.errors import WtshError
from wtsh.git import branch_exists, current_branch, discover, is_dirty, list_worktrees
from wtsh.state import Store
from wtsh.workspace import RunOptions, prepare


@pytest.fixture
def store(repo):
    return Store(discover(repo))


def run(repo, store, **opts):
    ws = prepare(discover(repo), store, RunOptions(**opts))
    return ws


def done(ws):
    if ws.lock:
        ws.lock.close()


def test_new_workspace(repo, store):
    ws = run(repo, store, name="a")
    assert ws.path == repo / ".wtsh" / "a"
    assert current_branch(ws.path) == "wtsh/a"
    assert ws.cleanup
    assert store.is_running("a")
    assert store.load("a").owns_branch
    assert store.find_worktree("a") == ws.path


def test_auto_name_and_from(repo, store):
    first = git(repo, "rev-parse", "HEAD")
    commit(repo, "second")
    ws = run(repo, store, from_ref="HEAD~1")
    assert git(ws.path, "rev-parse", "HEAD") == first
    assert store.load(ws.name).base == first


def _fake_auto_names(monkeypatch, names):
    queue = iter(names)
    monkeypatch.setattr("wtsh.workspace.auto_name", lambda: next(queue))


def test_auto_name_colliding_with_record_is_regenerated(repo, store, monkeypatch):
    first = run(repo, store, name="dup")
    done(first)
    _fake_auto_names(monkeypatch, ["dup", "fresh"])
    ws = run(repo, store)
    assert ws.name == "fresh"
    assert store.load("dup").branch == "wtsh/dup"
    assert current_branch(ws.path) == "wtsh/fresh"
    done(ws)


def test_auto_name_colliding_with_branch_is_regenerated(repo, store, monkeypatch):
    git(repo, "branch", "wtsh/taken")
    _fake_auto_names(monkeypatch, ["taken", "fresh"])
    ws = run(repo, store)
    assert ws.name == "fresh"
    assert current_branch(ws.path) == "wtsh/fresh"
    assert branch_exists(repo, "wtsh/taken")
    assert store.load("taken") is None
    done(ws)


def test_exclude_added_once_and_main_stays_clean(repo, store):
    done(run(repo, store, name="a"))
    done(run(repo, store, name="b"))
    assert (repo / ".git" / "info" / "exclude").read_text().count("/.wtsh/\n") == 1
    assert not is_dirty(repo)


def assert_nothing_left(repo, store):
    assert not branch_exists(repo, "wtsh/a")
    assert store.load("a") is None
    assert len(list_worktrees(repo)) == 1
    assert not store.is_running("a")


@pytest.mark.parametrize("text", ['setup = ["false"]', "copy = 'x'"])
def test_failure_leaves_nothing(repo, store, text):
    (repo / ".wtsh.toml").write_text(text)
    with pytest.raises(WtshError):
        run(repo, store, name="a")
    assert_nothing_left(repo, store)


def test_setup_runs_in_worktree_with_env(repo, store):
    (repo / ".wtsh.toml").write_text('setup = ["env > out"]')
    ws = run(repo, store, name="a")
    out = (ws.path / "out").read_text().splitlines()
    assert "WTSH_NAME=a" in out
    assert f"WTSH_PATH={ws.path}" in out


def test_setup_failure_keeps_existing_branch(repo, store):
    git(repo, "branch", "feature")
    (repo / ".wtsh.toml").write_text('setup = ["false"]')
    with pytest.raises(WtshError):
        run(repo, store, branch="feature")
    assert branch_exists(repo, "feature")
    assert store.load("feature") is None


def test_resume_keeps_base_and_skips_setup(repo, store):
    (repo / ".wtsh.toml").write_text('setup = ["echo x >> setup.log"]')
    ws = run(repo, store, name="a")
    base = store.load("a").base
    commit(ws.path, "work")
    done(ws)
    ws = run(repo, store, name="a")
    assert store.load("a").base == base
    assert (ws.path / "setup.log").read_text() == "x\n"


def test_resume_follows_rename(repo, store):
    ws = run(repo, store, name="a")
    git(ws.path, "branch", "-m", "renamed")
    done(ws)
    done(run(repo, store, name="a"))
    assert store.load("a").branch == "renamed"


def test_resume_after_directory_deleted_by_hand(repo, store, tmp_path):
    ws = run(repo, store, name="a")
    commit(ws.path, "work")
    done(ws)
    os.rename(ws.path, tmp_path / "moved-away")
    ws = run(repo, store, name="a")
    assert (ws.path / "work").exists()


def test_resume_branch_only(repo, store):
    ws = run(repo, store, name="a")
    commit(ws.path, "work")
    done(ws)
    git(repo, "worktree", "remove", str(ws.path))
    ws = run(repo, store, name="a")
    assert (ws.path / "work").exists()


def test_second_session_shares_the_worktree(repo, store):
    first = run(repo, store, name="a")
    second = run(repo, store, name="a")
    assert first.path == second.path


def test_nested_run_uses_main_root_and_current_head(repo, store):
    outer = run(repo, store, name="a")
    commit(outer.path, "work")
    inner = run(outer.path, store, name="b")
    assert inner.path == repo / ".wtsh" / "b"
    assert (inner.path / "work").exists()


def test_existing_branch_is_not_owned(repo, store):
    git(repo, "branch", "feature/x")
    ws = run(repo, store, branch="feature/x")
    assert ws.name == "feature-x"
    assert not store.load("feature-x").owns_branch
    done(ws)
    assert run(repo, store, branch="feature/x").path == ws.path


def test_new_branch_given_by_b_is_owned(repo, store):
    ws = run(repo, store, branch="topic", name="t")
    assert current_branch(ws.path) == "topic"
    assert store.load("t").owns_branch


def test_remote_only_branch_prints_hint(repo, store, caplog):
    git(repo, "update-ref", "refs/remotes/origin/x", "HEAD")
    run(repo, store, branch="x")
    assert "--from origin/x" in caplog.text


def test_remote_hint_not_printed_when_creation_fails(repo, store, caplog):
    git(repo, "update-ref", "refs/remotes/origin/x", "HEAD")
    (repo / ".wtsh" / "x").mkdir(parents=True)
    (repo / ".wtsh" / "x" / "occupied").write_text("")
    with pytest.raises(WtshError):
        run(repo, store, branch="x")
    assert "--from" not in caplog.text


@pytest.mark.parametrize(
    "opts, message",
    [
        ({"worktree": ".", "name": "n"}, "-w cannot be combined"),
        ({"name": "a", "from_ref": "HEAD"}, "--from"),
        ({"name": "a", "branch": "main"}, "uses branch"),
        ({"branch": "spare", "from_ref": "HEAD"}, "--from"),
        ({"branch": "main"}, "-w"),
        ({"branch": "wtsh/a", "name": "other"}, "-n a"),
        ({"name": "orphan"}, "already exists"),
        ({"branch": "spare-x", "name": "s"}, "uses branch"),
        ({"name": "gone"}, "wtsh remove gone"),
        ({"worktree": "/"}, "not a worktree"),
        ({"name": "x", "from_ref": "nope"}, "unknown revision"),
        ({"name": "a/b"}, "invalid name"),
    ],
)
def test_rejected_options(repo, store, opts, message):
    done(run(repo, store, name="a"))
    done(run(repo, store, name="s", branch="spare-y"))
    gone = run(repo, store, name="gone")
    done(gone)
    git(repo, "worktree", "remove", str(gone.path))
    git(repo, "branch", "-D", "wtsh/gone")
    git(repo, "branch", "spare")
    git(repo, "branch", "wtsh/orphan")
    with pytest.raises(WtshError, match=message):
        run(repo, store, **opts)


def test_unmanaged_w_has_no_cleanup(repo, store, tmp_path):
    git(repo, "worktree", "add", "-b", "other", str(tmp_path / "other"))
    ws = run(repo, store, worktree=str(tmp_path / "other"))
    assert (ws.name, ws.cleanup, ws.lock) == (None, False, None)


def test_b_on_hand_deleted_unmanaged_worktree_suggests_prune(repo, store, tmp_path):
    other = tmp_path / "other"
    git(repo, "worktree", "add", "-b", "other", str(other))
    shutil.rmtree(other)
    with pytest.raises(WtshError, match="git worktree prune") as info:
        run(repo, store, branch="other")
    assert "use -w" not in str(info.value)


def test_w_on_managed_worktree_holds_its_lock(repo, store):
    first = run(repo, store, name="a")
    done(first)
    ws = run(repo, store, worktree=str(first.path))
    assert (ws.name, ws.cleanup) == ("a", False)
    assert store.is_running("a")


def test_name_differing_only_in_case_from_a_record_is_rejected(repo, store):
    done(run(repo, store, name="Foo"))
    with pytest.raises(WtshError, match="differs only in case from Foo"):
        run(repo, store, name="foo")
    assert [r.name for r in store.all()] == ["Foo"]


def test_exact_name_still_resumes(repo, store):
    done(run(repo, store, name="Foo"))
    ws = run(repo, store, name="Foo")
    assert ws.name == "Foo"
    done(ws)


def test_name_differing_only_in_case_from_a_branch_is_rejected(repo, store):
    git(repo, "branch", "wtsh/Bar")
    with pytest.raises(WtshError, match="differs only in case from wtsh/Bar"):
        run(repo, store, name="bar")
    assert store.all() == []


def test_new_b_branch_differing_only_in_case_is_rejected(repo, store):
    git(repo, "branch", "Topic")
    with pytest.raises(WtshError, match="differs only in case from Topic"):
        run(repo, store, name="t", branch="topic")
    assert store.all() == []


def _track_link(repo, outside, entry=".wtsh"):
    outside.mkdir()
    (repo / entry).parent.mkdir(exist_ok=True)
    (repo / entry).symlink_to(outside)
    git(repo, "add", "-f", entry)
    git(repo, "commit", "-m", "link")


def _state(repo):
    return (
        git(repo, "worktree", "list"),
        git(repo, "for-each-ref", "refs/heads/"),
    )


def _assert_refused(repo, outside, *args, cwd=None):
    before = _state(repo)
    result = wtsh(cwd or repo, "run", *args, "--", "true")
    assert result.returncode == 125, result.stderr
    assert "tracked symlink" in result.stderr
    assert list(outside.iterdir()) == []
    assert _state(repo) == before


@pytest.mark.parametrize("args", [(), ("-n", "a"), ("-b", "topic")])
def test_tracked_wtsh_link_is_refused(repo, tmp_path, args):
    outside = tmp_path / "outside"
    _track_link(repo, outside)
    _assert_refused(repo, outside, *args)


def test_tracked_wtsh_link_is_refused_from_a_linked_worktree(repo, tmp_path):
    linked = tmp_path / "linked"
    git(repo, "worktree", "add", str(linked), "-b", "other")
    outside = tmp_path / "outside"
    _track_link(repo, outside)
    _assert_refused(repo, outside, "-n", "a", cwd=linked)


def test_tracked_wtsh_link_is_refused_on_resume(repo, store, tmp_path):
    ws = run(repo, store, name="a")
    done(ws)
    git(repo, "worktree", "remove", str(ws.path))
    (repo / ".wtsh").rmdir()
    outside = tmp_path / "outside"
    _track_link(repo, outside)
    _assert_refused(repo, outside, "-n", "a")
    assert store.load("a").branch == "wtsh/a"


def test_tracked_wtsh_link_differing_in_case_is_refused(repo, tmp_path):
    outside = tmp_path / "outside"
    _track_link(repo, outside, ".WTSH")
    if not (repo / ".wtsh").is_symlink():
        pytest.skip("case-sensitive filesystem")
    _assert_refused(repo, outside, "-n", "a")


@pytest.mark.parametrize("tracked_below", [False, True])
def test_untracked_wtsh_link_is_allowed(repo, tmp_path, tracked_below):
    if tracked_below:  # tracked files under .wtsh/, then replaced by the user's own link
        (repo / ".wtsh").mkdir()
        git(repo, "config", "core.excludesFile", os.devnull)
        commit(repo, ".wtsh/file")
        shutil.rmtree(repo / ".wtsh")
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    (repo / ".wtsh").symlink_to(outside)
    result = wtsh(repo, "run", "-n", "a", "--", "pwd", "-P")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(outside / "a")


@pytest.mark.parametrize("args", [("-n", "a"), ("-b", "a")])
def test_tracked_link_at_the_worktree_path_is_refused(repo, tmp_path, args):
    outside = tmp_path / "outside"
    _track_link(repo, outside, ".wtsh/a")
    _assert_refused(repo, outside, *args)


def test_tracked_link_at_the_worktree_path_is_refused_on_resume(repo, store, tmp_path):
    ws = run(repo, store, name="a")
    done(ws)
    git(repo, "worktree", "remove", str(ws.path))
    outside = tmp_path / "outside"
    _track_link(repo, outside, ".wtsh/a")
    _assert_refused(repo, outside, "-n", "a")
    assert store.load("a").branch == "wtsh/a"


def test_tracked_link_at_the_worktree_path_differing_in_case_is_refused(repo, tmp_path):
    outside = tmp_path / "outside"
    _track_link(repo, outside, ".wtsh/evil")
    if not (repo / ".wtsh" / "EVIL").is_symlink():
        pytest.skip("case-sensitive filesystem")
    _assert_refused(repo, outside, "-n", "EVIL")


def test_untracked_link_at_the_worktree_path_is_allowed(repo, tmp_path):
    # An unrelated tracked link whose directory became a file must not get in the way.
    (repo / "d").mkdir()
    _track_link(repo, tmp_path / "unrelated", "d/l")
    shutil.rmtree(repo / "d")
    (repo / "d").write_text("now a file\n")
    outside = tmp_path.resolve() / "outside"
    outside.mkdir()
    (repo / ".wtsh").mkdir()
    (repo / ".wtsh" / "a").symlink_to(outside)
    result = wtsh(repo, "run", "-n", "a", "--", "pwd", "-P")
    assert result.returncode == 0, result.stderr
    assert result.stdout.strip() == str(outside)
