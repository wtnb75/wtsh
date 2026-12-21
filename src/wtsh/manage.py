"""`wtsh list` and `wtsh remove`."""

import logging
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path

from .cleanup import Prompt, remove_worktree_and_branch
from .errors import WtshError
from .git import (
    Repo,
    current_branch,
    git,
    has_unreachable_commits,
    in_progress,
    is_ancestor,
    is_dirty,
)
from .state import Record, Store, validate_name
from .workspace import current_record_branch

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    name: str
    branch: str
    state: str
    path: Path | None


def _state(repo: Repo, store: Store, record: Record) -> tuple[str, Path | None]:
    path = store.find_worktree(record.name)
    if path is not None and not path.is_dir():
        path = None
    if store.is_running(record.name):
        return "running", path
    branch = current_record_branch(repo, store, record)
    if path is None:
        return ("branch-only" if branch else "missing"), None
    if is_dirty(path) or in_progress(path):
        return "dirty", path
    if current_branch(path) is None and has_unreachable_commits(path):
        return "committed", path
    tip = f"refs/heads/{branch}" if branch else git(path, "rev-parse", "HEAD").stdout.strip()
    return ("clean" if is_ancestor(repo.main_worktree, tip, record.base) else "committed"), path


def list_entries(repo: Repo, store: Store) -> list[Entry]:
    entries = []
    with store.mutex():
        for record in store.all():
            state, path = _state(repo, store, record)
            entries.append(Entry(record.name, record.branch, state, path))
    return entries


def remove(
    repo: Repo,
    store: Store,
    names: Sequence[str],
    *,
    force: bool,
    delete_branch: bool,
    prompt: Prompt | None,
) -> bool:
    ok = True
    for name in names:
        try:
            ok = _remove(repo, store, name, force, delete_branch, prompt) and ok
        except (WtshError, OSError) as e:
            log.error("%s: %s", name, e)
            ok = False
    return ok


def _remove(
    repo: Repo,
    store: Store,
    name: str,
    force: bool,
    delete_branch: bool,
    prompt: Prompt | None,
) -> bool:
    validate_name(name)
    with store.mutex():
        if store.load(name) is None:
            raise WtshError("no such worktree")
        lock = store.lock(name)
        if not lock.try_exclusive():
            lock.close()
            raise WtshError("in use by a running command")
    # The exclusive lock is held through the prompt; the mutex is not.
    try:
        path = store.find_worktree(name)
        present = path is not None and path.is_dir()
        dirty = False
        if present and not force:
            if current_branch(path) is None and has_unreachable_commits(path):
                raise WtshError(
                    "the detached HEAD has commits on no branch; use -f to discard them"
                )
            dirty = is_dirty(path) or in_progress(path)
            if dirty and not (prompt and prompt(f"wtsh: {path} has uncommitted work. Delete it?")):
                raise WtshError("it has uncommitted work; use -f to delete it")
        with store.mutex():
            record = store.load(name)
            if record is None or store.find_worktree(name) != path:
                raise WtshError("it changed while waiting; try again")
            if present:
                return remove_worktree_and_branch(
                    repo, store, record, path, force or dirty, delete_branch
                )
            return _forget(repo, store, record, path, delete_branch)
    finally:
        lock.close()


def _forget(
    repo: Repo, store: Store, record: Record, path: Path | None, delete_branch: bool
) -> bool:
    """Drop the record of a worktree that no longer has a directory."""
    main = repo.main_worktree
    if path is not None:  # still registered
        git(main, "worktree", "remove", "--force", str(path))
    if current_record_branch(repo, store, record):
        if delete_branch and record.owns_branch:
            git(main, "branch", "-D", record.branch)
            log.info("deleted branch %s", record.branch)
        else:
            log.warning(
                "kept branch %s; use it again with: wtsh run -b %s", record.branch, record.branch
            )
    store.delete(record.name)
    return True
