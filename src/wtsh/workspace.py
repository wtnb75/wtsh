"""Create or resume the worktree a command runs in."""

import logging
import os
from dataclasses import dataclass
from pathlib import Path

from .config import Config, child_env, copy_files, load_config, run_setup
from .errors import WtshError
from .git import (
    Repo,
    branch_differing_in_case,
    branch_exists,
    current_branch,
    git,
    is_tracked_symlink,
    list_worktrees,
    rev_parse,
    was_renamed_from,
)
from .signals import interruptible, uninterrupted
from .state import Record, SessionLock, Store, auto_name, name_from_branch, validate_name

log = logging.getLogger(__name__)

WORKTREE_DIR = ".wtsh"


@dataclass(frozen=True)
class RunOptions:
    name: str | None = None
    from_ref: str | None = None
    branch: str | None = None
    worktree: str | None = None


@dataclass
class Workspace:
    name: str | None
    path: Path
    cleanup: bool
    lock: SessionLock | None


@dataclass
class _Opened:
    workspace: Workspace
    created: bool = False
    new_record: bool = False
    new_branch: str | None = None
    setup_lock: SessionLock | None = None


def current_record_branch(repo: Repo, store: Store, record: Record) -> str | None:
    """Return the recorded branch, following a rename made inside its worktree."""
    if branch_exists(repo.main_worktree, record.branch):
        return record.branch
    path = store.find_worktree(record.name)
    if path is None or not path.is_dir():
        return None
    current = current_branch(path)
    if current is None or not was_renamed_from(repo.main_worktree, current, record.branch):
        return None
    record.branch = current
    store.save(record)
    return current


def prepare(repo: Repo, store: Store, opts: RunOptions) -> Workspace:
    ws = _prepare(repo, store, opts)
    if log.isEnabledFor(logging.INFO):
        log.info("worktree %s on branch %s", ws.path, current_branch(ws.path) or "(detached HEAD)")
    return ws


def _prepare(repo: Repo, store: Store, opts: RunOptions) -> Workspace:
    if opts.worktree is not None:
        if (opts.name, opts.from_ref, opts.branch) != (None, None, None):
            raise WtshError("-w cannot be combined with other options")
        return _existing(repo, store, opts.worktree)
    name: str | None
    if opts.name is not None:
        name = opts.name
    elif opts.branch is not None:
        name = name_from_branch(opts.branch)
    else:
        name = None  # automatic: chosen under the mutex, so that it is not taken
    if name is not None:
        try:
            validate_name(name)
        except WtshError:
            # A branch that is itself the name is a bad branch name, which -n would not fix.
            if opts.name is None and name != opts.branch:
                raise WtshError(
                    f"cannot make a name from branch {opts.branch!r}; give one with -n"
                ) from None
            raise
    opened, config = _open_after_setup(repo, store, name, opts)
    if opened.setup_lock:
        try:
            _set_up(repo, store, opened, config)
        finally:
            opened.setup_lock.close()
    return opened.workspace


def _unused_auto_name(repo: Repo, store: Store) -> str:
    """Return an automatic name with no record and no branch; call it under the mutex."""
    while True:
        name = auto_name()
        if store.load(name) is None and not branch_exists(repo.main_worktree, f"wtsh/{name}"):
            return name


def _open_after_setup(
    repo: Repo, store: Store, name: str | None, opts: RunOptions
) -> tuple[_Opened, Config]:
    """Open `name` (None: a new automatic name), first waiting while another run sets it up."""
    while True:
        config = load_config(repo.toplevel)  # it may have changed during a wait
        with store.mutex():
            chosen = name if name is not None else _unused_auto_name(repo, store)
            setup = store.setup_lock(chosen)
            # Take the setup lock before anything is created, so that nothing blocks later.
            if setup.try_exclusive():
                try:
                    # A mark left by a killed run: its worktree may be half set up.
                    if setup.is_unfinished() and store.load(chosen):
                        raise _unfinished(chosen)
                    opened = _open(repo, store, chosen, opts)
                except BaseException:
                    setup.close()
                    raise
                if opened.created:
                    setup.mark_unfinished(True)
                    opened.setup_lock = setup
                else:
                    setup.close()
                return opened, config
            # Shared fails during a setup; it succeeds if only waking waiters are left.
            in_setup = not setup.try_shared()
        # Wait without the mutex: the other run needs it to finish.
        try:
            if in_setup:
                log.info("waiting for %s to be set up (Ctrl-C to cancel)", chosen)
                setup.wait_shared()
                # Still unfinished: that run was killed, or could not roll back.
                if setup.is_unfinished() and store.load(chosen):
                    raise _unfinished(chosen)
            else:
                setup.wait_exclusive()
        finally:
            setup.close()


def _existing(repo: Repo, store: Store, worktree: str) -> Workspace:
    path = Path(worktree).resolve()
    if path not in [w.path for w in list_worktrees(repo.main_worktree)] or not path.is_dir():
        raise WtshError(f"not a worktree of this repository: {worktree}")
    with store.mutex():
        name = store.name_of(path)
        if name is None or store.load(name) is None:
            return Workspace(None, path, cleanup=False, lock=None)
        lock = _shared(store.lock(name), name)
    return Workspace(name, path, cleanup=False, lock=lock)


def _unfinished(name: str) -> WtshError:
    return WtshError(f"setup of {name} did not finish; run: wtsh remove {name}")


def _busy(name: str) -> WtshError:
    return WtshError(f"{name} is busy (being set up or cleaned up)")


def _shared(lock: SessionLock, name: str) -> SessionLock:
    if not lock.try_shared():
        raise _busy(name)
    return lock


def _exclusive(store: Store, name: str) -> SessionLock:
    lock = store.lock(name)
    if not lock.try_exclusive():
        raise _busy(name)
    return lock


def _exclude_worktree_dir(repo: Repo) -> None:
    path = repo.common_dir / "info" / "exclude"
    line = f"/{WORKTREE_DIR}/"
    text = path.read_text(errors="surrogateescape") if path.exists() else ""
    if line in text.splitlines():
        return
    path.parent.mkdir(exist_ok=True)
    separator = "" if not text or text.endswith("\n") else "\n"
    path.write_text(f"{text}{separator}{line}\n", errors="surrogateescape")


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


def _refuse_tracked_link(repo: Repo, name: str) -> None:
    """A tracked symlink at `.wtsh` or `.wtsh/<name>` would let the repository place
    worktrees anywhere.

    A link that the user made and git does not track is allowed.
    """
    root = repo.main_worktree / WORKTREE_DIR
    for path in (root, root / name):
        if path.is_symlink() and is_tracked_symlink(repo.main_worktree, path):
            raise WtshError(f"{path} is a tracked symlink; remove it from the repository")


def _open(repo: Repo, store: Store, name: str, opts: RunOptions) -> _Opened:
    _refuse_tracked_link(repo, name)
    record = store.load(name)
    # No worktree carries a marker named `name`, yet `.wtsh/<name>` is a registered worktree.
    # The cheap marker lookup goes first; git is asked only when it finds none.
    stray = repo.main_worktree / WORKTREE_DIR / name
    if (
        store.find_worktree(name) is None
        and stray.is_dir()
        and stray in [w.path for w in list_worktrees(repo.main_worktree)]
    ):
        raise WtshError(
            f"{name} is broken (wtsh was killed while creating it); run: wtsh remove {name}"
        )
    # On a case-insensitive filesystem `load` may find the record of a name that differs in case.
    for other in store.all():
        if other.name != name and other.name.casefold() == name.casefold():
            raise WtshError(f"{name} differs only in case from {other.name}; use another name")
    if record:
        return _resume(repo, store, record, opts)
    return _create(repo, store, name, opts)


def _resume(repo: Repo, store: Store, record: Record, opts: RunOptions) -> _Opened:
    name = record.name
    if opts.from_ref is not None:
        raise WtshError(f"{name} already exists; --from only applies to a new worktree")
    branch = current_record_branch(repo, store, record)
    if opts.branch is not None and opts.branch != record.branch:
        raise WtshError(f"{name} uses branch {record.branch}; choose another name with -n")
    path = store.find_worktree(name)
    if path is not None and path.is_dir():
        lock = _shared(store.lock(name), name)
        return _Opened(Workspace(name, path, cleanup=True, lock=lock))
    if branch is None:
        raise WtshError(f"branch {record.branch} of {name} is gone; run: wtsh remove {name}")
    lock = _exclusive(store, name)
    if path is not None:  # registered, but the directory was deleted by hand
        git(repo.main_worktree, "worktree", "remove", "--force", str(path))
    path = repo.main_worktree / WORKTREE_DIR / name
    _exclude_worktree_dir(repo)
    git(repo.main_worktree, "worktree", "add", str(path), branch)
    store.mark(path, name)
    return _Opened(Workspace(name, path, cleanup=True, lock=lock), created=True)


def _create(repo: Repo, store: Store, name: str, opts: RunOptions) -> _Opened:
    main = repo.main_worktree
    wanted = opts.branch if opts.branch is not None else f"wtsh/{name}"
    clash = branch_differing_in_case(main, wanted)
    if clash is not None:
        raise WtshError(f"branch {wanted} differs only in case from {clash}; use another name")
    existing = opts.branch is not None and branch_exists(main, opts.branch)
    if existing:
        branch = opts.branch
        if opts.from_ref is not None:
            raise WtshError(f"branch {branch} already exists; --from cannot be used")
        _refuse_checked_out(repo, store, branch)
        base = rev_parse(main, f"refs/heads/{branch}")
    else:
        branch = opts.branch if opts.branch is not None else f"wtsh/{name}"
        if opts.branch is None and branch_exists(main, branch):
            raise WtshError(f"branch {branch} already exists; use -b {branch}")
        base = rev_parse(repo.toplevel, opts.from_ref or "HEAD")
    hint = not existing and opts.branch is not None and opts.from_ref is None

    lock = _exclusive(store, name)
    path = main / WORKTREE_DIR / name
    _exclude_worktree_dir(repo)
    if existing:
        git(main, "worktree", "add", str(path), branch)
    else:
        git(main, "worktree", "add", "-b", branch, str(path), base)
    if hint:
        _hint_remote_branch(repo, branch)
    store.save(Record(name=name, branch=branch, base=base, owns_branch=not existing))
    store.mark(path, name)
    return _Opened(
        Workspace(name, path, cleanup=True, lock=lock),
        created=True,
        new_record=True,
        new_branch=None if existing else branch,
    )


def _refuse_checked_out(repo: Repo, store: Store, branch: str) -> None:
    for worktree in list_worktrees(repo.main_worktree):
        if worktree.branch != branch:
            continue
        if not worktree.path.is_dir():
            raise WtshError(
                f"{branch} is registered at {worktree.path}, but the directory is gone; "
                "run `git worktree prune` and try again"
            )
        managed = store.name_of(worktree.path)
        option = f"-n {managed}" if managed else f"-w {worktree.path}"
        raise WtshError(f"{branch} is checked out at {worktree.path}; use {option}")


def _hint_remote_branch(repo: Repo, branch: str) -> None:
    for remote in git(repo.main_worktree, "remote").stdout.split() or ["origin"]:
        ref = f"refs/remotes/{remote}/{branch}"
        if git(repo.main_worktree, "show-ref", "--verify", "-q", ref, check=False).returncode == 0:
            log.warning(
                "creating %s from HEAD; use --from %s/%s to start from the remote branch",
                branch,
                remote,
                branch,
            )
            return


def _set_up(repo: Repo, store: Store, opened: _Opened, config: Config) -> None:
    ws = opened.workspace
    with interruptible():
        try:
            copy_files(repo.toplevel, ws.path, config)
            env = child_env(
                os.environ,
                name=ws.name,
                path=ws.path,
                root=repo.toplevel,
                branch=current_branch(ws.path),
            )
            run_setup(ws.path, config.setup, env)
        except BaseException:
            with uninterrupted():
                _roll_back(repo, store, opened)
            raise
    opened.setup_lock.mark_unfinished(False)
    with store.mutex():
        _shared(ws.lock, ws.name)


def _roll_back(repo: Repo, store: Store, opened: _Opened) -> None:
    ws = opened.workspace
    with store.mutex():
        removed = git(
            repo.main_worktree, "worktree", "remove", "--force", str(ws.path), check=False
        )
        if removed.returncode != 0:
            log.warning("kept %s: %s", ws.path, removed.stderr.strip())
        else:
            opened.setup_lock.mark_unfinished(False)
            if opened.new_branch:
                git(repo.main_worktree, "branch", "-D", opened.new_branch, check=False)
            if opened.new_record:
                store.delete(ws.name)
        ws.lock.close()
