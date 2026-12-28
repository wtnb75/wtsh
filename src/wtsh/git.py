"""Thin wrappers around the git command line."""

import logging
import os
import re
import subprocess
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .errors import WtshError

log = logging.getLogger(__name__)

# Repository-specific variables (`git rev-parse --local-env-vars`) that would
# redirect git away from the directory we run it in. GIT_CONFIG_PARAMETERS and
# GIT_CONFIG_COUNT are kept on purpose: they carry the user's `git -c`.
GIT_LOCAL_VARS = (
    "GIT_ALTERNATE_OBJECT_DIRECTORIES",
    "GIT_CONFIG",
    "GIT_OBJECT_DIRECTORY",
    "GIT_DIR",
    "GIT_WORK_TREE",
    "GIT_IMPLICIT_WORK_TREE",
    "GIT_GRAFT_FILE",
    "GIT_INDEX_FILE",
    "GIT_NO_REPLACE_OBJECTS",
    "GIT_REPLACE_REF_BASE",
    "GIT_PREFIX",
    "GIT_SHALLOW_FILE",
    "GIT_COMMON_DIR",
)

IN_PROGRESS_MARKERS = (
    "rebase-merge",
    "rebase-apply",
    "MERGE_HEAD",
    "CHERRY_PICK_HEAD",
    "REVERT_HEAD",
    "BISECT_LOG",
)

# HEAD reflog subjects of the operations that create a commit. Amends and rebases are left out.
COMMIT_SUBJECT = re.compile(
    r"(commit( \((?!amend\))[^)]*\))?|cherry-pick|revert|am):|merge |pull[ :]"
)
# A rebase step creates no commit of its own to report. `pull --rebase` logs its steps under the
# pull command line, e.g. `pull -r (pick): msg`, which looks like a pull. The command line may
# itself contain parentheses (branch names, such as `(pick)`), so a subject that ends in the
# result of a merge is a real pull merge, not a step.
REBASE_STEP_SUBJECT = re.compile(
    r"pull\b.*?\s\((?:start|pick|reword|edit|squash|fixup|continue|merge|skip|finish)\): "
    r"(?!Merge made by the |In-index merge$)"
)
# A fast-forward records a commit that already existed.
FAST_FORWARD_SUBJECT = re.compile(
    r"(?:(?:merge|pull)\b.*: Fast-forward|cherry-pick: fast-forward)$"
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


def without_git_local_vars(env: Mapping[str, str]) -> dict[str, str]:
    """Copy `env` without the variables that would redirect git away from its directory."""
    return {k: v for k, v in env.items() if k not in GIT_LOCAL_VARS}


def git(
    cwd: Path, *args: str, check: bool = True, stdin: str | None = None
) -> subprocess.CompletedProcess[str]:
    env = without_git_local_vars(os.environ)
    env["LC_ALL"] = "C"
    log.debug("git %s (in %s)", " ".join(args), cwd)
    try:
        result = subprocess.run(
            ["git", *args],
            cwd=cwd,
            env=env,
            capture_output=True,
            text=True,
            errors="surrogateescape",
            input=stdin,
        )
    except OSError as e:
        raise WtshError(f"cannot run git: {e}") from e
    if check and result.returncode != 0:
        raise WtshError(f"git {' '.join(args)}: {result.stderr.strip()}")
    return result


def _output(cwd: Path, *args: str) -> str:
    return git(cwd, *args).stdout.rstrip("\n")


def discover(cwd: Path) -> Repo:
    if git(cwd, "rev-parse", "--is-bare-repository", check=False).stdout.strip() == "true":
        raise WtshError("bare repositories are not supported")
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


def is_tracked_symlink(root: Path, link: Path) -> bool:
    """Whether the symlink `link`, somewhere under `root`, is one that the index tracks."""
    target = link.lstat()
    depth = len(link.relative_to(root).parts)
    for entry in git(root, "ls-files", "-s", "-z").stdout.split("\0"):
        meta, _, name = entry.partition("\t")
        if not meta.startswith("120000 ") or name.count("/") != depth - 1:
            continue
        # Compare the files, not the names: the filesystem may ignore case (`.WTSH`).
        try:
            if os.path.samestat((root / name).lstat(), target):
                return True
        except OSError:  # gone, or a parent directory is now a file or a link loop
            continue
    return False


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


def branch_differing_in_case(cwd: Path, branch: str) -> str | None:
    """Return a local branch whose name equals `branch` only when case is ignored."""
    out = git(cwd, "for-each-ref", "--format=%(refname:short)", "refs/heads/").stdout
    branches = out.splitlines()
    if branch in branches:  # an exact match is the branch itself, not a clash
        return None
    folded = branch.casefold()
    return next((other for other in branches if other.casefold() == folded), None)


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


def unsaved_work(wt: Path) -> tuple[list[str], bool]:
    """What cleaning up would lose: (lost commits, uncommitted work or operation in progress)."""
    return lost_commits(wt), is_dirty(wt) or in_progress(wt)


def has_unreachable_commits(wt: Path) -> bool:
    # Not --all: it includes HEAD itself and would always report nothing.
    args = ("rev-list", "-n", "1", "HEAD", "--not", "--branches", "--tags", "--remotes")
    return bool(_output(wt, *args))


def creates_commit(subject: str) -> bool:
    """Whether a HEAD reflog subject records an operation that creates a commit."""
    return bool(COMMIT_SUBJECT.match(subject)) and not REBASE_STEP_SUBJECT.match(subject)


def committed_in_head_reflog(wt: Path) -> list[tuple[str, str]]:
    """The (commit, reflog subject) pairs that the HEAD reflog records as created, oldest first."""
    log = git(wt, "reflog", "show", "--format=%H%x09%gs", "HEAD", check=False)
    commits = []
    for line in reversed(log.stdout.splitlines()):  # the log is newest first
        commit, _, subject = line.partition("\t")
        if creates_commit(subject):
            commits.append((commit, subject))
    return commits


def branch_reflog_entries(wt: Path) -> list[tuple[str, str]]:
    """The (commit, reflog subject) pairs of the reflogs of all local branches."""
    # Full names: git resolves a short one such as `HEAD` or `worktrees/<name>/HEAD` to the
    # worktree's own HEAD. So does a symbolic ref to HEAD even by its full name, so skip
    # symbolic refs; a branch one points to is listed itself.
    refs = git(wt, "for-each-ref", "--format=%(refname) %(symref)", "refs/heads/").stdout
    # Split on newlines only (ref names may contain other line separators, but no spaces).
    pairs = (line.partition(" ") for line in refs.split("\n") if line)
    names = "".join(f"{name}\n" for name, _, symref in pairs if not symref)
    if not names:
        return []  # given no revision, `log -g` would read the HEAD reflog
    out = git(wt, "log", "-g", "--format=%H%x09%gs", "--stdin", stdin=names).stdout
    entries = (line.partition("\t") for line in out.splitlines())
    return [(commit, subject) for commit, _, subject in entries]


def lost_commits(wt: Path) -> list[str]:
    """Commits that cleaning up the worktree would lose, oldest first.

    These are the commits made in the worktree (by commit, cherry-pick, revert, merge, am or
    pull, read from the HEAD reflog) that no branch, tag or remote reaches and whose creation
    no branch reflog records. The lines of amends and rebases are ignored, but a commit made by
    hand during a rebase counts: keeping a worktree needlessly is better than losing a commit.
    A detached HEAD that is itself on no branch counts too.
    """
    made = committed_in_head_reflog(wt)
    if made:
        # One call for all of them. It also lists unreachable ancestors, so filter by `made`.
        args = ("rev-list", "--ignore-missing", "--stdin")
        refs = ("--not", "--branches", "--tags", "--remotes")
        hashes = "\n".join(commit for commit, _ in made)
        unreachable = set(git(wt, *args, *refs, stdin=hashes).stdout.split())
        made = [(commit, subject) for commit, subject in made if commit in unreachable]
    if made:
        # Made on a branch, then amended or reset away: the branch reflog has the same subject.
        # A commit that only arrived there (fast-forward, reset) has another one.
        # Read only now: there may be many branches.
        on_branches = {
            (commit, subject)
            for commit, subject in branch_reflog_entries(wt)
            if not FAST_FORWARD_SUBJECT.match(subject)
        }
        made = [entry for entry in made if entry not in on_branches]
    lost = list(dict.fromkeys(commit for commit, _ in made))
    if not lost and current_branch(wt) is None and has_unreachable_commits(wt):
        lost.append(_output(wt, "rev-parse", "HEAD"))
    return lost


def is_ancestor(cwd: Path, a: str, b: str) -> bool:
    return git(cwd, "merge-base", "--is-ancestor", a, b, check=False).returncode == 0


def was_renamed_from(cwd: Path, branch: str, old: str) -> bool:
    """Whether the reflog of `branch` records that it used to be called `old`."""
    prefix = f"Branch: renamed refs/heads/{old} to "
    log = git(cwd, "log", "-g", "--format=%gs", f"refs/heads/{branch}", "--", check=False)
    return any(line.startswith(prefix) for line in log.stdout.splitlines())
