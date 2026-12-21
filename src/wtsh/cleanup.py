"""Decide what happens to a worktree once its command has exited."""

import logging
import sys
import termios
from collections.abc import Callable

from .git import (
    Repo,
    current_branch,
    git,
    in_progress,
    is_ancestor,
    is_dirty,
    lost_commits,
)
from .state import Record, Store
from .workspace import Workspace, current_record_branch

Prompt = Callable[[str], bool]

log = logging.getLogger(__name__)


def terminal_prompt() -> Prompt | None:
    if not (sys.stdin.isatty() and sys.stderr.isatty()):
        return None

    def prompt(message: str) -> bool:
        try:
            termios.tcflush(sys.stdin.fileno(), termios.TCIFLUSH)  # drop type-ahead
            print(f"{message} [y/N] ", end="", file=sys.stderr, flush=True)
            return sys.stdin.readline().strip().lower() in ("y", "yes")
        except KeyboardInterrupt:
            try:
                print(file=sys.stderr)
            except OSError:
                pass  # the terminal is gone: go on with the cleanup
            return False
        except (OSError, termios.error):
            return False

    return prompt


def cleanup(repo: Repo, store: Store, ws: Workspace, prompt: Prompt | None) -> None:
    if ws.lock is None:
        return
    try:
        if not ws.cleanup:
            return
        # Only the last session cleans up. The exclusive lock is then held through the
        # prompt, while the repository mutex is released so other runs can proceed.
        with store.mutex():
            if not ws.lock.try_exclusive():
                return
        _finish(repo, store, ws.name, prompt)
    finally:
        ws.lock.close()


def _keep(record: Record, path, reason: str) -> None:
    branch = current_branch(path) or "(detached HEAD)"
    log.warning("kept %s on %s: %s", path, branch, reason)
    log.warning("resume with: wtsh run -n %s -- <cmd>", record.name)


def _finish(repo: Repo, store: Store, name: str, prompt: Prompt | None) -> None:
    record = store.load(name)
    path = store.find_worktree(name)
    if record is None or path is None or not path.is_dir():
        return
    current_record_branch(repo, store, record)
    lost = lost_commits(path)
    if lost:
        _keep(record, path, f"commits made on a detached HEAD are on no branch: {' '.join(lost)}")
        return
    force = is_dirty(path) or in_progress(path)
    if force and not (prompt and prompt(f"wtsh: {path} has uncommitted work. Delete it?")):
        _keep(record, path, "it has uncommitted work")
        return
    with store.mutex():
        if store.load(name) is None or store.find_worktree(name) != path:
            return
        remove_worktree_and_branch(repo, store, record, path, force)


def remove_worktree_and_branch(
    repo: Repo, store: Store, record: Record, path, force: bool, delete_branch: bool = False
) -> bool:
    """Remove the worktree, then the branch if wtsh made it and nothing would be lost.

    `delete_branch` also deletes a wtsh-made branch that has commits. Call under mutex().
    """
    options = ["--force"] if force else []
    removed = git(repo.main_worktree, "worktree", "remove", *options, str(path), check=False)
    if removed.returncode != 0:
        _keep(record, path, removed.stderr.strip())
        return False
    log.info("removed %s", path)
    return drop_branch(repo, store, record, delete_branch)


def drop_branch(repo: Repo, store: Store, record: Record, delete_branch: bool) -> bool:
    main = repo.main_worktree
    if current_record_branch(repo, store, record) is None:
        store.delete(record.name)
        return True
    unused = is_ancestor(main, f"refs/heads/{record.branch}", record.base)
    if record.owns_branch and (delete_branch or unused):
        deleted = git(main, "branch", "-D", record.branch, check=False)
        if deleted.returncode != 0:
            log.warning("kept branch %s: %s", record.branch, deleted.stderr.strip())
            return False
        log.info("deleted branch %s", record.branch)
        store.delete(record.name)
    else:
        log.warning(
            "kept branch %s; resume with: wtsh run -n %s -- <cmd>", record.branch, record.name
        )
    return True
