import pytest
from conftest import git

from wtsh.errors import WtshError
from wtsh.git import discover
from wtsh.state import Record, Store, auto_name, name_from_branch, validate_name


@pytest.fixture
def store(repo):
    return Store(discover(repo))


def test_record_roundtrip(store):
    assert store.load("a") is None
    assert store.all() == []
    b = Record(name="b", branch="wtsh/b", base="123", owns_branch=True)
    a = Record(name="a", branch="x", base="456", owns_branch=False)
    store.save(b)
    store.save(a)
    assert store.load("b") == b
    assert store.all() == [a, b]
    store.delete("b")
    store.delete("b")
    assert store.load("b") is None


@pytest.mark.parametrize("bad", ["", ".", "..", "a/b", "-x", "a b", "x.lock"])
def test_invalid_names(repo, bad):
    with pytest.raises(WtshError):
        validate_name(bad)


def test_generated_names_are_valid(repo):
    validate_name(auto_name())
    assert auto_name() != auto_name()
    assert name_from_branch("feature/x@1") == "feature-x-1"


def test_shared_locks_block_exclusive(store):
    a, b = store.lock("n"), store.lock("n")
    assert a.try_shared() and b.try_shared()
    assert store.is_running("n")
    assert not a.try_exclusive()
    a.close()
    assert b.try_exclusive()
    b.close()
    assert not store.is_running("n")


def test_mutex_is_reusable(store):
    with store.mutex():
        pass
    with store.mutex():
        pass


def test_find_worktree_after_move(repo, store, tmp_path):
    one, two = tmp_path.resolve() / "one", tmp_path.resolve() / "two"
    git(repo, "worktree", "add", "-b", "x", str(one))
    store.mark(one, "n")
    assert store.name_of(one) == "n"
    assert store.name_of(repo) is None
    git(repo, "worktree", "move", str(one), str(two))
    assert store.find_worktree("n") == two
    assert store.find_worktree("other") is None
