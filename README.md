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
