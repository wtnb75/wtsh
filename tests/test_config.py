import os
import subprocess

import pytest

from wtsh.config import Config, child_env, copy_files, load_config, run_setup
from wtsh.errors import WtshError


def test_load_config(tmp_path):
    assert load_config(tmp_path) == Config()
    (tmp_path / ".wtsh.toml").write_text('copy = [".env"]\nsetup = ["true"]\n')
    assert load_config(tmp_path) == Config(copy=(".env",), setup=("true",))


def test_load_config_reads_the_hooks(tmp_path):
    (tmp_path / ".wtsh.toml").write_text('before = ["a", "b"]\nafter = ["c"]\nteardown = ["d"]\n')
    assert load_config(tmp_path) == Config(before=("a", "b"), after=("c",), teardown=("d",))


_PER_OS = """
copy = ["a"]
exclude = ["x"]
[os.linux]
copy = ["b"]
[os.darwin]
exclude = ["node_modules"]
setup = ["pnpm install"]
"""


@pytest.mark.parametrize(
    ("platform", "expected"),
    [
        ("linux", Config(copy=("a", "b"), exclude=("x",))),
        ("darwin", Config(copy=("a",), exclude=("x", "node_modules"), setup=("pnpm install",))),
        ("freebsd14", Config(copy=("a",), exclude=("x",))),
    ],
)
def test_load_config_merges_the_os_section(tmp_path, monkeypatch, platform, expected):
    monkeypatch.setattr("wtsh.config.sys.platform", platform)
    (tmp_path / ".wtsh.toml").write_text(_PER_OS)
    assert load_config(tmp_path) == expected


@pytest.mark.parametrize(
    "text",
    [
        "exclude = 'a'",
        "os = 1",
        "[os]\nlinux = 1",
        "[os.windows]",
        "[os.linux]\ncpy = []",
        "[os.linux]\nsetup = 'a'",
        "[os.darwin]\ncopy = ['../x']",
        "[os.linux.os.linux]",
        "copy = ",
        "copy = 'a'",
        "setup = [1]",
        "cpy = []",
        "copy = ['/etc/passwd']",
        "copy = ['../x']",
        "copy = ['**a']",
        "copy = ['a/**b']",
        "copy = ['**/a/**b']",
    ],
)
def test_invalid_config(tmp_path, text):
    (tmp_path / ".wtsh.toml").write_text(text)
    with pytest.raises(WtshError):
        load_config(tmp_path)


@pytest.mark.parametrize(
    "text",
    [
        "copy = ['**/a']",
        "copy = ['a/**/b']",
        "copy = ['**']",
        "copy = ['a/b']",
    ],
)
def test_valid_glob_config(tmp_path, text):
    (tmp_path / ".wtsh.toml").write_text(text)
    load_config(tmp_path)  # must not raise


@pytest.fixture
def dirs(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    return src, dst


def test_copy_keeps_existing_and_copies_nested(dirs):
    src, dst = dirs
    (src / ".env").write_text("new")
    (dst / ".env").write_text("old")
    (src / "conf").mkdir()
    (src / "conf" / "a b.txt").write_text("nested")
    (src / "link").symlink_to("conf/a b.txt")
    copy_files(src, dst, Config(copy=(".env", "conf", "link", "missing")))
    assert (dst / ".env").read_text() == "old"
    assert (dst / "conf" / "a b.txt").read_text() == "nested"
    assert os.readlink(dst / "link") == "conf/a b.txt"


def test_copy_skips_git_and_wtsh(dirs):
    src, dst = dirs
    for d in (".git", ".wtsh/a", "sub"):
        (src / d).mkdir(parents=True)
        (src / d / ".env").write_text("x")
    copy_files(src, dst, Config(copy=("**/.env", ".git", ".wtsh")))
    assert (dst / "sub" / ".env").exists()
    assert not (dst / ".git").exists()
    assert not (dst / ".wtsh").exists()


def test_copy_refuses_escaping_parent(dirs, tmp_path):
    src, dst = dirs
    outside = tmp_path / "outside"
    outside.mkdir()
    (src / "conf").mkdir()
    (src / "conf" / "x").write_text("x")
    (dst / "conf").symlink_to(outside)
    with pytest.raises(WtshError):
        copy_files(src, dst, Config(copy=("conf/x",)))
    assert not (outside / "x").exists()


def test_worktreeinclude_copies_only_ignored(repo, tmp_path):
    dst = tmp_path / "dst"
    dst.mkdir()
    (repo / ".gitignore").write_text("*.env\n")
    (repo / ".worktreeinclude").write_text("*.env\nnotes.txt\n")
    for name in ("a.env", "日本語.env", "notes.txt"):
        (repo / name).write_text(name)
    copy_files(repo, dst, Config())
    assert sorted(p.name for p in dst.iterdir()) == ["a.env", "日本語.env"]


def _write(root, *names):
    for name in names:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        (root / name).write_text("x")


def _copied(dst):
    return sorted(p.relative_to(dst).as_posix() for p in dst.rglob("*"))


@pytest.mark.parametrize(
    "config",
    [
        Config(exclude=("node_modules",)),
        Config(copy=("node_modules", "p"), exclude=("node_modules",)),
    ],
)
def test_exclude_applies_at_every_depth(repo, tmp_path, config):
    dst = tmp_path / "dst"
    dst.mkdir()
    (repo / ".gitignore").write_text("node_modules\n*.env\n")
    (repo / ".worktreeinclude").write_text("node_modules\n*.env\n")
    _write(repo, "a.env", "node_modules/m/i.js", "p/node_modules/m/i.js", "p/b.env")
    copy_files(repo, dst, config)
    assert _copied(dst) == ["a.env", "p", "p/b.env"]


def test_exclude_skips_tracked_files_and_nested_repositories(repo, tmp_path):
    dst = tmp_path / "dst"
    dst.mkdir()
    _write(repo, "node_modules/tracked", "node_modules/dep/f")
    subprocess.run(["git", "add", "-f", "node_modules/tracked"], cwd=repo, check=True)
    subprocess.run(["git", "init", "-q"], cwd=repo / "node_modules/dep", check=True)
    copy_files(repo, dst, Config(copy=("node_modules",), exclude=("node_modules",)))
    assert _copied(dst) == []


def test_exclude_negation_keeps_an_entry(repo, tmp_path):
    dst = tmp_path / "dst"
    dst.mkdir()
    _write(repo, "d/drop", "d/keep")
    copy_files(repo, dst, Config(copy=("d",), exclude=("d/*", "!d/keep")))
    assert _copied(dst) == ["d", "d/keep"]


@pytest.mark.parametrize("copy", ["vendor", "vendor/dep/*", "vendor/dep/node_modules/m"])
def test_exclude_applies_inside_a_nested_repository(repo, tmp_path, copy):
    dst = tmp_path / "dst"
    dst.mkdir()
    _write(repo, "vendor/dep/node_modules/m/i.js", "vendor/dep/a.log", "vendor/dep/keep")
    subprocess.run(["git", "init", "-q"], cwd=repo / "vendor/dep", check=True)
    copy_files(repo, dst, Config(copy=(copy,), exclude=("node_modules/", "**/*.log")))
    assert [p for p in _copied(dst) if "node_modules" in p or p.endswith(".log")] == []


def test_setup_runs_in_order_and_stops(tmp_path):
    with pytest.raises(WtshError):
        run_setup(tmp_path, ["echo 1 >> log", "false", "echo 2 >> log"], os.environ)
    assert (tmp_path / "log").read_text() == "1\n"


def test_nested_env_is_replaced(tmp_path):
    env = child_env(
        {"WTSH_NAME": "outer", "WTSH_BRANCH": "o", "GIT_DIR": "/x", "GIT_INDEX_FILE": "/y"},
        name=None,
        path=tmp_path,
        root=tmp_path,
        branch=None,
    )
    assert env == {"WTSH_PATH": str(tmp_path), "WTSH_ROOT": str(tmp_path)}


def test_child_env_drops_git_local_vars_but_keeps_config_params(tmp_path):
    env = child_env(
        {
            "GIT_OBJECT_DIRECTORY": "/o",
            "GIT_PREFIX": "p/",
            "GIT_CONFIG_PARAMETERS": "'a.b=c'",
            "GIT_CONFIG_COUNT": "1",
        },
        name=None,
        path=tmp_path,
        root=tmp_path,
        branch=None,
    )
    assert env["GIT_CONFIG_PARAMETERS"] == "'a.b=c'"
    assert env["GIT_CONFIG_COUNT"] == "1"
    assert "GIT_OBJECT_DIRECTORY" not in env
    assert "GIT_PREFIX" not in env
