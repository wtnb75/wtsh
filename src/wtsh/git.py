"""Thin wrappers around the git command line."""

import os
import subprocess
from dataclasses import dataclass
from pathlib import Path

from .errors import WtshError

# Variables that would redirect git away from the directory we run it in.
GIT_LOCAL_VARS = ("GIT_DIR", "GIT_WORK_TREE", "GIT_INDEX_FILE", "GIT_COMMON_DIR")

IN_PROGRESS_MARKERS = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)


@dataclass(frozen=True)
class Repo:
    toplevel: Path
    common_dir: Path
    main_worktree: Path


@dataclass(frozen=True)
class Worktree:
    path: Path
    head: str
    branch: str | None
    locked: bool
    prunable: bool


def git(cwd: Path, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    env = {k: v for k, v in os.environ.items() if k not in GIT_LOCAL_VARS}
    env["LC_ALL"] = "C"
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            errors="surrogateescape",
        )
    except OSError as e:
        raise WtshError(f"cannot run git: {e}") from e
    if check and result.returncode != 0:
        raise WtshError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def _output(cwd: Path, *args: str) -> str:
    return git(cwd, *args).stdout.rstrip("\n")


def discover(cwd: Path) -> Repo:
    inside = git(cwd, "rev-parse", "--is-inside-work-tree", check=False)
    if inside.returncode != 0 or inside.stdout.strip() != "true":
        raise WtshError("not inside a git working tree")
    if git(cwd, "rev-parse", "--verify", "-q", "HEAD", check=False).returncode != 0:
        raise WtshError("the repository has no commits yet")
    toplevel = Path(_output(cwd, "rev-parse", "--show-toplevel"))
    common = _output(cwd, "rev-parse", "--path-format=absolute", "--git-common-dir")
    main = list_worktrees(cwd)[0]
    if Path(common) == main.path:
        raise WtshError("bare repositories are not supported")
    return Repo(toplevel=toplevel, common_dir=Path(common), main_worktree=main.path)


def list_worktrees(cwd: Path) -> list[Worktree]:
    worktrees = []
    fields: dict[str, str] = {}
    # With -z every attribute ends in NUL and an empty attribute ends each record.
    for item in git(cwd, "worktree", "list", "--porcelain", "-z").stdout.split("\0"):
        if item:
            key, _, value = item.partition(" ")
            fields[key] = value
        elif fields:
            branch = fields.get("branch")
            worktrees.append(
                Worktree(
                    path=Path(fields["worktree"]),
                    head=fields.get("HEAD", ""),
                    branch=branch.removeprefix("refs/heads/") if branch else None,
                    locked="locked" in fields,
                    prunable="prunable" in fields,
                )
            )
            fields = {}
    return worktrees


def branch_exists(cwd: Path, branch: str) -> bool:
    ref = f"refs/heads/{branch}"
    return git(cwd, "show-ref", "--verify", "--quiet", ref, check=False).returncode == 0


def rev_parse(cwd: Path, ref: str) -> str:
    result = git(cwd, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}", check=False)
    if result.returncode != 0:
        raise WtshError(f"unknown revision: {ref}")
    return result.stdout.strip()


def current_branch(wt: Path) -> str | None:
    result = git(wt, "symbolic-ref", "-q", "--short", "HEAD", check=False)
    return result.stdout.strip() if result.returncode == 0 else None


def is_dirty(wt: Path) -> bool:
    return bool(_output(wt, "status", "--porcelain", "--untracked-files=all"))


def in_progress(wt: Path) -> bool:
    git_dir = Path(_output(wt, "rev-parse", "--absolute-git-dir"))
    return any((git_dir / marker).exists() for marker in IN_PROGRESS_MARKERS)


def has_unreachable_commits(wt: Path) -> bool:
    # Not --all: it includes HEAD itself and would always report nothing.
    args = ("rev-list", "-n", "1", "HEAD", "--not", "--branches", "--tags", "--remotes")
    return bool(_output(wt, *args))


def is_ancestor(cwd: Path, a: str, b: str) -> bool:
    return git(cwd, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def find_renamed(cwd: Path, old: str) -> str | None:
    """Return the branch that was renamed from `old`, according to the branch reflogs."""
    prefix = f"Branch: renamed refs/heads/{old} to "
    heads = _output(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads")
    for branch in heads.splitlines():
        log = git(cwd, "log", "-g", "--format=%gs", f"refs/heads/{branch}", "--", check=False)
        if any(line.startswith(prefix) for line in log.stdout.splitlines()):
            return branch
    return None
