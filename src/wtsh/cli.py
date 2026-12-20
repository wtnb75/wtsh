"""Command line interface."""

import argparse
import os
import sys
from collections.abc import Sequence
from pathlib import Path

from .cleanup import cleanup, note, terminal_prompt
from .errors import WtshError
from .git import Repo, current_branch, discover
from .config import child_env
from .runner import run_child, start_dir
from .state import Store
from .workspace import RunOptions, prepare

ERROR_EXIT = 125


class _Parser(argparse.ArgumentParser):
    def error(self, message: str):
        raise WtshError(f"{message}\n{self.format_usage().rstrip()}")


def _parser() -> _Parser:
    parser = _Parser(prog="wtsh", description="Run a command in a disposable git worktree.")
    commands = parser.add_subparsers(dest="command", required=True)
    run = commands.add_parser(
        "run",
        help="run a command in a worktree",
        usage="wtsh run [-n NAME] [--from REF] [-b BRANCH] [-w PATH] -- CMD [ARG ...]",
    )
    run.add_argument("-n", dest="name", help="create or resume the worktree NAME")
    run.add_argument("--from", dest="from_ref", metavar="REF", help="start point of a new branch")
    run.add_argument("-b", dest="branch", help="use (or create) BRANCH")
    run.add_argument("-w", dest="worktree", metavar="PATH", help="run in an existing worktree")
    return parser


def _run(repo: Repo, store: Store, opts: RunOptions, command: Sequence[str]) -> int:
    cwd = Path.cwd().resolve()
    ws = prepare(repo, store, opts)
    interrupted = False
    try:
        env = child_env(
            os.environ,
            name=ws.name,
            path=ws.path,
            root=repo.toplevel,
            branch=current_branch(ws.path),
        )
        result = run_child(command, start_dir(repo.toplevel, cwd, ws.path), env)
        interrupted = result.interrupted
    finally:
        try:
            cleanup(repo, store, ws, None if interrupted else terminal_prompt())
        except (WtshError, OSError) as e:
            note(f"cleanup failed, kept {ws.path}: {e}")
    return result.code


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    command: list[str] = []
    separated = argv[:1] == ["run"] and "--" in argv
    if separated:
        at = argv.index("--")
        argv, command = argv[:at], argv[at + 1 :]
    try:
        args = _parser().parse_args(argv)
        if args.command == "run" and not command:
            raise WtshError("usage: wtsh run [options] -- CMD [ARG ...]")
        repo = discover(Path.cwd())
        store = Store(repo)
        opts = RunOptions(args.name, args.from_ref, args.branch, args.worktree)
        return _run(repo, store, opts, command)
    except (WtshError, OSError) as e:
        note(str(e))
        return ERROR_EXIT
    except KeyboardInterrupt:
        return 130


def entry() -> None:
    sys.exit(main())
