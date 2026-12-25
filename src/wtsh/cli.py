"""Command line interface."""

import argparse
import json
import logging
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .cleanup import cleanup, terminal_prompt
from .config import Config, child_env, load_config, run_hooks
from .errors import WtshError
from .git import Repo, current_branch, discover
from .logs import setup_logging
from .manage import list_entries, remove
from .runner import run_child, start_dir
from .signals import Terminated
from .state import Store
from .workspace import RunOptions, prepare

ERROR_EXIT = 125

log = logging.getLogger(__name__)


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise WtshError(f"{message}\n{self.format_usage().rstrip()}")


def _parser() -> _Parser:
    parser = _Parser(prog="wtsh", description="Run a command in a disposable git worktree.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run",
        help="run a command in a worktree",
        usage="wtsh run [-v|-q] [-n NAME] [--from REF] [-b BRANCH] [-w PATH] [-- CMD [ARG ...]]",
    )
    run.add_argument("-n", dest="name", help="create or resume the worktree NAME")
    run.add_argument("--from", dest="from_ref", metavar="REF", help="start point of a new branch")
    run.add_argument("-b", dest="branch", help="use (or create) BRANCH")
    run.add_argument("-w", dest="worktree", metavar="PATH", help="run in an existing worktree")
    list_cmd = commands.add_parser("list", help="list the worktrees wtsh manages")
    list_cmd.add_argument(
        "--format",
        dest="format",
        choices=["table", "json"],
        default="table",
        help="output format (default: table)",
    )
    rm = commands.add_parser("remove", help="remove worktrees")
    rm.add_argument("names", nargs="+", metavar="NAME")
    rm.add_argument("-f", dest="force", action="store_true", help="discard uncommitted work")
    rm.add_argument(
        "-D", dest="delete_branch", action="store_true", help="also delete branches with commits"
    )
    for sub in (run, list_cmd, rm):
        sub.add_argument("-v", dest="verbose", action="count", default=0, help="more messages")
        sub.add_argument(
            "-q", dest="quiet", action="count", default=0, help="fewer messages (-qq: errors only)"
        )
    return parser


def _list(repo: Repo, store: Store, fmt: str = "table") -> None:
    entries = list_entries(repo, store)
    if fmt == "json":
        print(
            json.dumps(
                [
                    {
                        "name": e.name,
                        "branch": e.branch,
                        "state": e.state,
                        "path": str(e.path) if e.path is not None else None,
                    }
                    for e in entries
                ]
            )
        )
        return
    rows = [("NAME", "BRANCH", "STATE", "PATH")]
    for e in entries:
        rows.append((e.name, e.branch, e.state, str(e.path or "-")))
    widths = [max(len(row[i]) for row in rows) for i in range(3)]
    for row in rows:
        print("  ".join([*(c.ljust(w) for c, w in zip(row, widths, strict=False)), row[3]]))


def _run(
    repo: Repo, store: Store, opts: RunOptions, command: Sequence[str], *, shell: bool = False
) -> int:
    cwd = Path.cwd().resolve()
    # `-w` runs the command in a worktree that wtsh does not look after: no hooks there, and
    # `.wtsh.toml` stays unread, as before.
    hooks = opts.worktree is None
    # A mistake in it is reported before anything is created.
    config = load_config(repo.toplevel) if hooks else Config()
    ws = prepare(repo, store, opts)
    interrupted = False
    try:
        if shell:
            label = f"{ws.name} {ws.path}" if ws.name is not None else str(ws.path)
            print(f"wtsh: {label}", file=sys.stderr)
        env = child_env(
            os.environ,
            name=ws.name,
            path=ws.path,
            root=repo.toplevel,
            branch=current_branch(ws.path),
        )
        if hooks:
            run_hooks("before", ws.path, config.before, env)
        result = run_child(command, start_dir(repo.toplevel, cwd, ws.path), env, ws.lock)
        interrupted = result.interrupted
        if hooks:
            # Even a command that failed or was stopped leaves something to clean up.
            run_hooks("after", ws.path, config.after, {**env, "WTSH_EXIT_CODE": str(result.code)})
    except KeyboardInterrupt:
        interrupted = True  # no question can be asked now: keep what is not clean
        raise
    finally:
        try:
            cleanup(repo, store, ws, None if interrupted else terminal_prompt())
        except (WtshError, OSError) as e:
            log.error("cleanup failed, kept %s: %s", ws.path, e)
    return result.code


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    command: list[str] = []
    separated = argv[:1] == ["run"] and "--" in argv
    if separated:
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1 :]
    configured = False
    try:
        args = _parser().parse_args(argv)
        setup_logging(args.verbose - args.quiet, os.environ)
        configured = True
        shell = args.command == "run" and not command
        if shell:
            command = [os.environ.get("SHELL") or "/bin/sh"]
        repo = discover(Path.cwd())
        store = Store(repo)
        if args.command == "list":
            _list(repo, store, args.format)
            return 0
        if args.command == "remove":
            ok = remove(
                repo,
                store,
                args.names,
                force=args.force,
                delete_branch=args.delete_branch,
                prompt=terminal_prompt(),
            )
            return 0 if ok else ERROR_EXIT
        opts = RunOptions(args.name, args.from_ref, args.branch, args.worktree)
        return _run(repo, store, opts, command, shell=shell)
    except (WtshError, OSError) as e:
        if not configured:
            setup_logging(0, os.environ)
        log.error("%s", e)
        return ERROR_EXIT
    except Terminated as e:
        return 128 + e.signum
    except KeyboardInterrupt:
        return 130


def _silence_stderr() -> None:
    """Make the interpreter's final stderr flush harmless.

    When the terminal is gone, a failed flush at shutdown would replace the
    exit code with 120.
    """
    try:
        sys.stderr.flush()
    except (OSError, ValueError):
        devnull = os.open(os.devnull, os.O_WRONLY)
        try:
            os.dup2(devnull, 2)
        finally:
            os.close(devnull)
        sys.stderr = open(os.devnull, "w")  # noqa: SIM115


def entry() -> None:
    code = main()
    _silence_stderr()
    sys.exit(code)
