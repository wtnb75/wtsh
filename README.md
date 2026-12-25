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

## More

The details are in the [wiki](https://github.com/wtnb75/wtsh/wiki): the commands and their
options, the `.wtsh.toml` settings (`copy`, `exclude`, `setup`, `before`, `after`,
`teardown`), the environment variables, logging (`-v`, `-q`, `WTSH_LOG_LEVEL`) and how the
cleanup decides.

`exclude` takes gitignore patterns for files not to copy, from `.worktreeinclude` or `copy`.
With `exclude` set, empty directories are not copied. Inside nested repositories and
submodules, only patterns without a `/` (or starting with `**/`) apply. `[os.linux]` and
`[os.darwin]` take the same settings and add them to the top-level ones on that OS:

```toml
[os.darwin]
exclude = ["node_modules"]
setup = ["pnpm install"]
```

The commands in `.wtsh.toml` run as they are, with your permissions. Do not use it in a
repository that you do not trust.
