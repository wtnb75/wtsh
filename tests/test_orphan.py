import contextlib
import os
import signal
import subprocess
import sys
import time

from wtsh.git import discover
from wtsh.manage import list_entries, remove
from wtsh.state import Store


def test_child_keeps_the_lock_after_wtsh_is_killed(repo, tmp_path):
    started = tmp_path / "started"
    script = f"echo $$ > {started}; exec sleep 30"
    wtsh = subprocess.Popen(
        [sys.executable, "-m", "wtsh", "run", "-n", "orphan", "--", "sh", "-c", script],
        cwd=repo,
        stdin=subprocess.DEVNULL,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        for _ in range(100):
            if started.exists():
                break
            time.sleep(0.1)
        assert started.exists()
        wtsh.kill()
        wtsh.wait()
        store = Store(discover(repo))
        with store.mutex():
            assert store.is_running("orphan")
        states = {e.name: e.state for e in list_entries(discover(repo), store)}
        assert states["orphan"] == "running"
        path = store.find_worktree("orphan")
        assert not remove(
            discover(repo), store, ["orphan"], force=True, delete_branch=False, prompt=None
        )
        assert path is not None and path.is_dir()
        assert store.load("orphan") is not None
    finally:
        # Stop wtsh and its child even when `started` never appeared.
        with contextlib.suppress(ProcessLookupError, PermissionError):
            os.killpg(wtsh.pid, signal.SIGKILL)
        wtsh.wait()
        if started.exists():
            with contextlib.suppress(ProcessLookupError, ValueError):
                os.kill(int(started.read_text()), signal.SIGKILL)
