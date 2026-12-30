"""Cloning a whole directory with one `clonefile` call."""

import os
import shutil
import stat
import subprocess
import sys

import pytest
from conftest import git, wtsh

from wtsh.config import Config, copy_files
from wtsh.errors import WtshError

MODES = ("copy", "include")


class _Clone:
    """A stand-in for `_clone_file` that also runs where `clonefile` does not exist."""

    def __init__(self, dirs_fail=False):
        self.dirs_fail = dirs_fail
        self.dirs = []
        self.files = []

    def __call__(self, source, target):
        if not source.is_dir():
            self.files.append(source)
            return False
        self.dirs.append(source)
        if self.dirs_fail:
            return False
        shutil.copytree(source, target, symlinks=True)
        return True


@pytest.fixture
def clone(monkeypatch):
    fake = _Clone()
    monkeypatch.setattr("wtsh.config.sys.platform", "darwin")
    monkeypatch.setattr("wtsh.config._clone_file", fake)
    return fake


def _write(root, *names):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text(name)


def _config(repo, mode, exclude=()):
    if mode == "copy":
        return Config(copy=("d",), exclude=exclude)
    (repo / ".gitignore").write_text("d\n")
    (repo / ".worktreeinclude").write_text("d\n")
    return Config(exclude=exclude)


def _tree(root):
    out = {}
    for path in sorted(root.rglob("*")):
        name = path.relative_to(root).as_posix()
        if path.is_symlink():
            out[name] = ("link", os.readlink(path))
        elif path.is_dir():
            out[name] = ("dir",)
        else:
            out[name] = ("file", path.read_text())
    return out


def _file_by_file(repo, dst, config, monkeypatch):
    """The result without any directory clone."""
    with monkeypatch.context() as patch:
        patch.setattr("wtsh.config._clone_file", _Clone(dirs_fail=True))
        dst.mkdir()
        copy_files(repo, dst, config)
    return _tree(dst)


def _cloned(clone, repo):
    return [p.relative_to(repo).as_posix() for p in clone.dirs]


@pytest.mark.parametrize("mode", MODES)
def test_clones_the_top_directory_once(repo, tmp_path, clone, mode):
    _write(repo, "d/a", "d/sub/b", "d/sub/deeper/c")
    dst = tmp_path / "dst"
    dst.mkdir()
    copy_files(repo, dst, _config(repo, mode))
    assert _cloned(clone, repo) == ["d"]
    assert clone.files == []
    assert sorted(_tree(dst)) == ["d", "d/a", "d/sub", "d/sub/b", "d/sub/deeper", "d/sub/deeper/c"]


@pytest.mark.parametrize("mode", MODES)
def test_clones_a_directory_with_wanted_symlinks(repo, tmp_path, clone, mode):
    _write(repo, "d/pkg/cli", "d/.bin/keep")
    (repo / "d/.bin/cli").symlink_to("../pkg/cli")
    (repo / "d/.bin/pkg").symlink_to("../pkg")
    dst = tmp_path / "dst"
    dst.mkdir()
    copy_files(repo, dst, _config(repo, mode))
    assert _cloned(clone, repo) == ["d"]
    assert clone.files == []
    assert os.readlink(dst / "d/.bin/cli") == "../pkg/cli"
    assert os.readlink(dst / "d/.bin/pkg") == "../pkg"


def test_copy_and_include_together_clone_once(repo, tmp_path, clone):
    _write(repo, "d/a", "d/sub/b")
    _config(repo, "include")
    dst = tmp_path / "dst"
    dst.mkdir()
    copy_files(repo, dst, Config(copy=("d", "d/**")))
    assert _cloned(clone, repo) == ["d"]
    assert clone.files == []


def test_clones_below_a_directory_that_already_exists(repo, tmp_path, clone):
    _write(repo, "p/q/d/a")
    (repo / ".gitignore").write_text("d\n")
    (repo / ".worktreeinclude").write_text("d\n")
    dst = tmp_path / "dst"
    (dst / "p").mkdir(parents=True)
    copy_files(repo, dst, Config())
    assert _cloned(clone, repo) == ["p/q"]
    assert (dst / "p/q/d/a").read_text() == "p/q/d/a"


def test_copy_clones_a_directory_with_empty_directories(repo, tmp_path, clone):
    _write(repo, "d/a")
    (repo / "d/empty").mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    copy_files(repo, dst, Config(copy=("d",)))
    assert _cloned(clone, repo) == ["d"]
    assert (dst / "d/empty").is_dir()


def test_copies_through_a_symlink_in_a_cloned_directory(repo, tmp_path, clone):
    _write(repo, "d/a", "e/f")
    (repo / "d/link").symlink_to("../e")
    dst = tmp_path / "dst"
    (dst / "e").mkdir(parents=True)
    copy_files(repo, dst, Config(copy=("d", "d/*/f")))
    assert _cloned(clone, repo) == ["d"]
    assert os.readlink(dst / "d/link") == "../e"
    assert (dst / "e/f").read_text() == "e/f"


def test_refuses_to_copy_through_an_outside_symlink_in_a_cloned_directory(repo, tmp_path, clone):
    _write(repo, "d/a")
    _write(tmp_path, "outside/f")
    (repo / "d/link").symlink_to(tmp_path / "outside")
    dst = tmp_path / "dst"
    dst.mkdir()
    with pytest.raises(WtshError, match="refusing to copy outside"):
        copy_files(repo, dst, Config(copy=("d", "d/*/f")))
    assert _cloned(clone, repo) == ["d"]


def _existing(repo, dst):
    (dst / "d/bad").mkdir(parents=True)
    (dst / "d/bad/a").write_text("old")


def _excluded(repo, dst):
    _write(repo, "d/bad/x.log")


def _git(repo, dst):
    subprocess.run(["git", "init", "-q", str(repo / "d/bad")], check=True)


def _wtsh_dir(repo, dst):
    _write(repo, "d/bad/.wtsh/f")


def _file_link(repo, dst):
    (repo / "d/bad/link").symlink_to("a")
    (repo / ".worktreeinclude").write_text("a\nf\n")  # the link is not wanted


def _dir_link(repo, dst):
    (repo / "d/bad/link").symlink_to("../clean")
    (repo / ".worktreeinclude").write_text("a\nf\n")


def _excluded_link(repo, dst):
    (repo / "d/bad/x.log").symlink_to("a")


def _empty(repo, dst):
    (repo / "d/bad/empty").mkdir()


def _only_empty(repo, dst):
    (repo / "d/bad/a").unlink()
    (repo / "d/bad/empty/inner").mkdir(parents=True)


def _tracked(repo, dst):
    _write(repo, "d/bad/tracked")
    subprocess.run(["git", "add", "-f", "d/bad/tracked"], cwd=repo, check=True)


def _not_included(repo, dst):
    _write(repo, "d/bad/other")
    (repo / ".worktreeinclude").write_text("a\nf\n")


def _fifo(repo, dst):
    os.mkfifo(repo / "d/bad/fifo")


@pytest.mark.parametrize(
    ("mode", "problem", "exclude"),
    [
        *((mode, _existing, ()) for mode in MODES),
        *((mode, _excluded, ("*.log",)) for mode in MODES),
        *((mode, _git, ()) for mode in MODES),
        *((mode, _wtsh_dir, ()) for mode in MODES),
        *((mode, _excluded_link, ("*.log",)) for mode in MODES),
        ("include", _file_link, ()),
        ("include", _dir_link, ()),
        ("include", _tracked, ()),
        ("include", _not_included, ()),
        ("include", _fifo, ()),
        ("include", _empty, ()),
        ("include", _only_empty, ()),
        ("copy", _empty, ("*.log",)),
        ("copy", _only_empty, ("*.log",)),
    ],
)
def test_does_not_clone_a_directory_with_a_problem(
    repo, tmp_path, monkeypatch, clone, mode, problem, exclude
):
    _write(repo, "d/bad/a", "d/clean/f")
    config = _config(repo, mode, exclude)
    dst = tmp_path / "dst"
    problem(repo, dst)
    expected_dst = tmp_path / "expected"
    if dst.exists():
        shutil.copytree(dst, expected_dst / "seed")
        shutil.copytree(dst, tmp_path / "file-by-file")
        with monkeypatch.context() as patch:
            patch.setattr("wtsh.config._clone_file", _Clone(dirs_fail=True))
            copy_files(repo, tmp_path / "file-by-file", config)
        expected = _tree(tmp_path / "file-by-file")
    else:
        dst.mkdir()
        expected = _file_by_file(repo, expected_dst, config, monkeypatch)
    copy_files(repo, dst, config)
    cloned = _cloned(clone, repo)
    assert "d" not in cloned
    assert "d/bad" not in cloned
    assert "d/clean" in cloned
    assert _tree(dst) == expected


@pytest.mark.skipif(not hasattr(os, "chflags"), reason="needs file flags")
def test_does_not_clone_a_directory_with_flags(repo, tmp_path, clone):
    _write(repo, "d/bad/a", "d/clean/f")
    dst = tmp_path / "dst"
    dst.mkdir()
    os.chflags(repo / "d/bad", stat.UF_APPEND)
    try:
        copy_files(repo, dst, Config(copy=("d",)))
    finally:
        os.chflags(repo / "d/bad", 0)
    assert _cloned(clone, repo) == ["d/clean"]
    assert (dst / "d/bad/a").read_text() == "d/bad/a"


def test_copy_of_a_fifo_still_fails(repo, tmp_path, clone):
    _write(repo, "d/a")
    os.mkfifo(repo / "d/fifo")
    dst = tmp_path / "dst"
    dst.mkdir()
    with pytest.raises(WtshError):
        copy_files(repo, dst, Config(copy=("d",)))
    assert clone.dirs == []


@pytest.mark.parametrize("mode", MODES)
def test_falls_back_to_files_when_the_clone_fails(repo, tmp_path, clone, mode):
    _write(repo, "d/a", "d/b", "d/sub/c", "d/sub/e")
    clone.dirs_fail = True
    dst = tmp_path / "dst"
    dst.mkdir()
    copy_files(repo, dst, _config(repo, mode))
    # Each directory is tried once, not once per file.
    assert _cloned(clone, repo) == ["d", "d/sub"]
    assert sorted(_tree(dst)) == ["d", "d/a", "d/b", "d/sub", "d/sub/c", "d/sub/e"]


@pytest.mark.parametrize("mode", MODES)
def test_does_not_clone_directories_on_other_platforms(repo, tmp_path, monkeypatch, clone, mode):
    monkeypatch.setattr("wtsh.config.sys.platform", "linux")
    _write(repo, "d/a", "d/sub/b")
    dst = tmp_path / "dst"
    dst.mkdir()
    copy_files(repo, dst, _config(repo, mode))
    assert clone.dirs == []
    assert sorted(_tree(dst)) == ["d", "d/a", "d/sub", "d/sub/b"]


@pytest.mark.parametrize("mode", MODES)
def test_refuses_to_clone_outside_the_repository(repo, tmp_path, clone, mode):
    _write(repo, "d/sub/a")
    config = _config(repo, mode)
    if mode == "copy":
        config = Config(copy=("d/sub",))
    outside = tmp_path / "outside"
    outside.mkdir()
    dst = tmp_path / "dst"
    dst.mkdir()
    (dst / "d").symlink_to(outside)
    with pytest.raises(WtshError):
        copy_files(repo, dst, config)
    assert clone.dirs == []
    assert list(outside.iterdir()) == []


@pytest.mark.parametrize("mode", MODES)
def test_cloned_read_only_directories_become_writable(repo, tmp_path, clone, mode):
    _write(repo, "d/ro/sub/a")
    config = _config(repo, mode)
    for name in ("d/ro/sub", "d/ro"):
        os.chmod(repo / name, 0o555)
    dst = tmp_path / "dst"
    dst.mkdir()
    try:
        copy_files(repo, dst, config)
        assert _cloned(clone, repo) == ["d"]
        for name in ("d/ro", "d/ro/sub"):
            assert stat.S_IMODE((dst / name).stat().st_mode) & stat.S_IRWXU == stat.S_IRWXU
            assert stat.S_IMODE((repo / name).stat().st_mode) == 0o555
    finally:
        for name in ("d/ro", "d/ro/sub"):
            os.chmod(repo / name, 0o755)


def test_read_only_directories_are_writable_after_an_interrupted_clone(
    repo, tmp_path, monkeypatch, clone
):
    _write(repo, "d/ro/a")
    os.chmod(repo / "d/ro", 0o555)
    dst = tmp_path / "dst"
    dst.mkdir()

    def interrupted(source, target):
        clone(source, target)
        raise KeyboardInterrupt

    monkeypatch.setattr("wtsh.config._clone_file", interrupted)
    try:
        with pytest.raises(KeyboardInterrupt):
            copy_files(repo, dst, Config(copy=("d",)))
        assert (dst / "d/ro").stat().st_mode & stat.S_IWUSR
    finally:
        os.chmod(repo / "d/ro", 0o755)


@pytest.mark.parametrize("mode", MODES)
def test_cleanup_removes_a_worktree_with_a_read_only_directory(repo, mode):
    _write(repo, "d/ro/sub/a")
    (repo / ".gitignore").write_text("d\n.wtsh.toml\n.worktreeinclude\n")
    git(repo, "add", ".gitignore")
    git(repo, "commit", "-qm", "ignore")
    if mode == "copy":
        (repo / ".wtsh.toml").write_text('copy = ["d"]\n')
    else:
        (repo / ".worktreeinclude").write_text("d\n")
    for name in ("d/ro/sub", "d/ro"):
        os.chmod(repo / name, 0o555)
    try:
        result = wtsh(repo, "run", "-n", "ro", "--", "test", "-f", "d/ro/sub/a")
        assert result.returncode == 0, result.stderr
        assert not (repo / ".wtsh" / "ro").exists(), result.stderr
    finally:
        for name in ("d/ro", "d/ro/sub"):
            os.chmod(repo / name, 0o755)


@pytest.mark.skipif(sys.platform != "darwin", reason="clonefile is macOS only")
def test_clones_a_real_directory(repo, tmp_path, monkeypatch):
    _write(repo, "d/a", "d/sub/b")
    (repo / "d/sub/link").symlink_to("../a")
    (repo / "d/sub").chmod(0o750)
    dst = tmp_path / "dst"
    dst.mkdir()

    def unexpected_copy2(*args, **kwargs):
        raise AssertionError("copy2 must not run when the directory is cloned")

    monkeypatch.setattr("wtsh.config.shutil.copy2", unexpected_copy2)
    copy_files(repo, dst, Config(copy=("d",)))
    assert (dst / "d/sub/b").read_text() == "d/sub/b"
    assert os.readlink(dst / "d/sub/link") == "../a"
    assert (dst / "d/a").stat().st_ino != (repo / "d/a").stat().st_ino
    # A directory made file by file would not keep the mode of the source.
    assert stat.S_IMODE((dst / "d/sub").stat().st_mode) == 0o750
