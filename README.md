# wtsh

Run a command, such as an AI agent, inside a disposable git worktree.

## Install

Requires Python 3.11 or later, git, and Linux or macOS.

```sh
uv tool install git+https://github.com/wtnb75/wtsh
```

## Usage

```sh
wtsh run -- bash                 # new worktree under .wtsh/, removed afterwards if unused
wtsh run -n fix-login -- claude  # named worktree; run it again to resume
wtsh list                        # show the worktrees wtsh manages (--format json for JSON)
wtsh remove fix-login            # remove one (-f discards changes, -D deletes its branch)
```

When the command exits, a worktree without changes is removed. Committed work stays on its
branch, and you are asked before uncommitted work is deleted. Files ignored by git are
deleted without asking.

If wtsh is killed while it creates a worktree, `wtsh list` shows it as `broken`. It is not
resumed: clean it up with `wtsh remove <name>` (add `-D` to delete its branch too).

## Logging

wtsh writes its own messages to stderr, one per line, such as `INFO wtsh.cleanup: removed /path`.
Add `-v` (debug) or `-q` (warnings only; `-qq`: errors only) after the subcommand, for example
`wtsh run -v -- bash`. `WTSH_LOG_LEVEL` (`debug`, `info`, `warning` or `error`) sets the level too,
and the options win. An invalid value is reported and `info` is used. The variable is passed on
to the command, so a nested `wtsh` logs the same way. The output of the command, the table of
`wtsh list` and the `[y/N]` questions are not affected.
