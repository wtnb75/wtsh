"""Failures must name their real cause and a remedy that works."""

import pytest
from conftest import commit, git, wtsh


def test_gone_branch_and_worktree(repo):
    assert wtsh(repo, "run", "-n", "a", "--", "true").returncode == 0
    wtsh(repo, "run", "-n", "gone", "--", "sh", "-c", "touch f && git add f && git commit -qm f")
    git(repo, "branch", "-D", "wtsh/gone")
    result = wtsh(repo, "run", "-n", "gone", "--", "true")
    assert result.returncode == 125
    assert "wtsh remove gone" in result.stderr
    assert wtsh(repo, "remove", "gone").returncode == 0
    assert wtsh(repo, "run", "-n", "gone", "--", "true").returncode == 0


def test_before_hook_removes_the_working_directory(repo):
    (repo / ".wtsh.toml").write_text("before = ['rm -r \"$WTSH_PATH\"']\n")
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    assert result.returncode == 125
    assert "command not found" not in result.stderr
    assert f"directory does not exist: {repo / '.wtsh' / 'a'}" in result.stderr


def test_command_not_found(repo):
    result = wtsh(repo, "run", "-n", "a", "--", "no-such-cmd")
    assert result.returncode == 127
    assert "command not found: no-such-cmd" in result.stderr


def test_branch_that_makes_no_name(repo):
    result = wtsh(repo, "run", "-b", "日本語", "--", "true")
    assert result.returncode == 125
    assert "日本語" in result.stderr
    assert "-n" in result.stderr
    assert "---" not in result.stderr
    assert wtsh(repo, "run", "-n", "ja", "-b", "日本語", "--", "true").returncode == 0


@pytest.mark.parametrize("args", [("-b", "a..b"), ("-n", "a b")])
def test_invalid_name_that_n_cannot_fix(repo, args):
    result = wtsh(repo, "run", *args, "--", "true")
    assert result.returncode == 125
    assert "invalid name" in result.stderr


def add_submodule(repo, tmp_path):
    library = tmp_path / "library"
    library.mkdir()
    git(library, "init", "-b", "main")
    commit(library, "f")
    git(repo, "-c", "protocol.file.allow=always", "submodule", "add", str(library), "lib")
    git(repo, "commit", "-m", "submodule")


INIT_SUBMODULE = "git -c protocol.file.allow=always submodule update -q --init"


def test_worktree_with_submodule(repo, tmp_path):
    add_submodule(repo, tmp_path)
    path = repo / ".wtsh" / "a"
    for args in (("run", "-n", "a", "--", "sh", "-c", INIT_SUBMODULE), ("remove", "a")):
        result = wtsh(repo, *args)
        assert path.is_dir()
        assert "wtsh remove -f a" in result.stderr
        assert "uncommitted changes" in result.stderr
    assert wtsh(repo, "remove", "-f", "a").returncode == 0
    assert not path.exists()


def test_locked_worktree_gets_no_force_hint(repo):
    result = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", 'git worktree lock "$WTSH_PATH"')
    assert (repo / ".wtsh" / "a").is_dir()
    assert "wtsh remove -f" not in result.stderr
