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
    in_progress,
    is_ancestor,
    is_dirty,
    list_worktrees,
    lost_commits,
)
from .state import Record, Store, validate_name
from .workspace import WORKTREE_DIR, current_record_branch

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Entry:
    name: str
    branch: str
    state: str
    path: Path | None


def unmarked_worktrees(repo: Repo, store: Store) -> dict[str, Path]:
    """Worktrees under .wtsh/ that have no marker: wtsh was killed while creating them."""
    root = repo.main_worktree / WORKTREE_DIR
    found = {}
    for worktree in list_worktrees(repo.main_worktree):
        path = worktree.path
        if path.parent != root or not path.is_dir():
            continue
        try:
            marked = store.name_of(path) is not None
        except WtshError:
            marked = False
        if not marked:
            found[path.name] = path
    return found


def _locate(repo: Repo, store: Store, name: str) -> Path | None:
    """Find the worktree of `name`, also when its marker is missing."""
    path = store.find_worktree(name)
    return path if path is not None else unmarked_worktrees(repo, store).get(name)


def _state(
    repo: Repo, store: Store, record: Record, unmarked: dict[str, Path]
) -> tuple[str, Path | None]:
    path = store.find_worktree(record.name)
    if path is None:
        path = unmarked.get(record.name)
        broken = path is not None
    else:
        broken = False
    if path is not None and not path.is_dir():
        path = None
    if store.is_running(record.name):
        return "running", path
    if broken or store.is_unfinished(record.name):
        return "broken", path
    branch = current_record_branch(repo, store, record)
    if path is None:
        return ("branch-only" if branch else "missing"), None
    if is_dirty(path) or in_progress(path):
        return "dirty", path
    if lost_commits(path):
        return "committed", path
    tip = f"refs/heads/{branch}" if branch else git(path, "rev-parse", "HEAD").stdout.strip()
    return ("clean" if is_ancestor(repo.main_worktree, tip, record.base) else "committed"), path


def list_entries(repo: Repo, store: Store) -> list[Entry]:
    entries = []
    with store.mutex():
        unmarked = unmarked_worktrees(repo, store)
        records = store.all()
        for record in records:
            state, path = _state(repo, store, record, unmarked)
            entries.append(Entry(record.name, record.branch, state, path))
        known = {record.name for record in records}
        for name, path in sorted(unmarked.items()):
            if name not in known:
                state = "running" if store.is_running(name) else "broken"
                entries.append(Entry(name, current_branch(path) or "-", state, path))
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
        if store.load(name) is None and name not in unmarked_worktrees(repo, store):
            raise WtshError("no such worktree")
        lock = store.lock(name)
        if not lock.try_exclusive():
            lock.close()
            raise WtshError("in use by a running command")
    # The exclusive lock is held through the prompt; the mutex is not.
    try:
        path = _locate(repo, store, name)
        present = path is not None and path.is_dir()
        dirty = False
        if present and not force:
            lost = lost_commits(path)
            if lost:
                raise WtshError(
                    f"commits made on a detached HEAD are on no branch: {' '.join(lost)}; "
                    "use -f to discard them"
                )
            dirty = is_dirty(path) or in_progress(path)
            if dirty and not (prompt and prompt(f"wtsh: {path} has uncommitted work. Delete it?")):
                raise WtshError("it has uncommitted work; use -f to delete it")
        with store.mutex():
            record = store.load(name)
            if _locate(repo, store, name) != path or (record is None and not present):
                raise WtshError("it changed while waiting; try again")
            if record is None:  # a worktree that wtsh was killed while creating
                return _remove_unrecorded(repo, name, path, force or dirty, delete_branch)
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


def _remove_unrecorded(repo: Repo, name: str, path: Path, force: bool, delete_branch: bool) -> bool:
    """Remove a worktree that has neither a record nor a marker. Call under mutex()."""
    branch = current_branch(path)
    options = ["--force"] if force else []
    git(repo.main_worktree, "worktree", "remove", *options, str(path))
    log.info("removed %s", path)
    if branch is None:
        return True
    if delete_branch and branch == f"wtsh/{name}":
        git(repo.main_worktree, "branch", "-D", branch)
        log.info("deleted branch %s", branch)
    else:
        log.warning(
            "kept branch %s; use it again with: wtsh run -b %s (-D deletes wtsh/%s)",
            branch,
            branch,
            name,
        )
    return True
