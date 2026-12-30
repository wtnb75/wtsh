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

## Shell

Run `wtsh run` without a command (or with only `--`) to open a non-login shell (`$SHELL`, or
`/bin/sh` if it is unset) in the worktree. wtsh prints the worktree name and path on stderr
when the shell starts, and exits with the shell's exit code.

To show the worktree in your prompt, read `WTSH_NAME` from your shell's rc file. With `-w`,
`WTSH_NAME` is unset for worktrees wtsh does not manage, so fall back to the last directory
name of `WTSH_PATH`:

```sh
# ~/.zshrc
if [[ -n $WTSH_PATH ]]; then
  PROMPT="[${WTSH_NAME:-${WTSH_PATH:t}}] $PROMPT"
fi

# ~/.bashrc
if [[ -n $WTSH_PATH ]]; then
  PS1="[${WTSH_NAME:-${WTSH_PATH##*/}}] $PS1"
fi
```

With starship:

```toml
# ~/.config/starship.toml
[custom.wtsh]
command = 'printf "%s" "${WTSH_NAME:-${WTSH_PATH##*/}}"'
when = 'test -n "$WTSH_PATH"'
shell = ["sh"]
```

wtsh does not inject rc files: every shell does that differently, and it would easily break
the order in which your own configuration is loaded.

## Copy or install?

A new worktree has only the tracked files. Use `.worktreeinclude` (or `copy`) for ignored
files that you cannot recreate, and `setup` in `.wtsh.toml` for what a command can rebuild.

| Case | Recommendation |
|---|---|
| `.env`, local settings | `.worktreeinclude` |
| Python `.venv` | `setup = ["uv sync"]`; do not copy or symlink it |
| `node_modules` with pnpm | `setup = ["pnpm install"]` |
| `node_modules` with npm or yarn, slow to install | `.worktreeinclude`, plus the install command in `setup` |

A copied or symlinked `.venv` still holds paths to the original one, so the worktree can
import the original source instead of its own. Copies are copy-on-write clones on macOS
and Linux where the filesystem supports it (on Linux, btrfs or XFS for example), and
regular copies elsewhere.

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
