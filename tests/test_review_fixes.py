import signal

import pytest
from conftest import commit, git, run_on_pty, wtsh

from wtsh.git import branch_exists, discover, list_worktrees
from wtsh.state import Store
from wtsh.workspace import RunOptions, current_record_branch, prepare


def test_old_rename_of_a_reused_name_is_not_followed(repo):
    store = Store(discover(repo))
    git(repo, "branch", "wtsh/fix")
    git(repo, "branch", "-m", "wtsh/fix", "0old")  # unrelated, older rename
    ws = prepare(discover(repo), store, RunOptions(name="fix"))
    git(ws.path, "branch", "-m", "zz-agent")
    commit(ws.path, "work")
    ws.lock.close()
    record = store.load("fix")
    assert current_record_branch(discover(repo), store, record) == "zz-agent"
    assert branch_exists(repo, "0old")


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP])
def test_signal_during_setup_rolls_back(repo, signum):
    (repo / ".wtsh.toml").write_text(f'setup = ["kill -{signum.value} $PPID; sleep 5"]\n')
    result = wtsh(repo, "run", "-n", "a", "--", "true")
    assert result.returncode == 128 + signum
    assert not (repo / ".wtsh" / "a").exists()
    assert not branch_exists(repo, "wtsh/a")
    assert Store(discover(repo)).load("a") is None
    assert len(list_worktrees(repo)) == 1


def test_prompt_waits_when_child_leaves_stdin_nonblocking(repo):
    script = "import os; os.set_blocking(0, False); open('f', 'w').close()"
    import sys

    output, _ = run_on_pty(
        repo, ["run", "-n", "a", "--", sys.executable, "-c", script], {b"[y/N]": b"y\n"}
    )
    assert b"[y/N]" in output
    assert not (repo / ".wtsh" / "a").exists()
