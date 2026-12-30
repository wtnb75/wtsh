"""A second run of a name that is still being set up waits for it."""

import os
import signal
import subprocess

import pytest
from conftest import LOOP_SECONDS, WTSH, kill_pidfile, run_on_pty, wait_for, wtsh

from wtsh.git import discover
from wtsh.state import Store

WAITING = "INFO wtsh.workspace: waiting for a to be set up"


def until_exists(path) -> str:
    return (
        f"n=0; while [ ! -e '{path}' ] && [ $n -lt {LOOP_SECONDS * 20} ]; do "
        f"sleep 0.05; n=$((n+1)); done"
    )


@pytest.fixture
def start(repo, tmp_path):
    """Start `wtsh run -n a` in the background; stderr goes to a file."""
    processes = []

    def _start(label, script):
        err = tmp_path / f"{label}.err"
        with err.open("w") as stderr:
            process = subprocess.Popen(
                [*WTSH, "run", "-n", "a", "--", "sh", "-c", script],
                cwd=repo,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=stderr,
                text=True,
                start_new_session=True,
                # A test runner may ignore SIGINT; the child must not inherit that.
                preexec_fn=lambda: signal.signal(signal.SIGINT, signal.SIG_DFL),
            )
        processes.append(process)
        return process, err

    yield _start
    for process in processes:
        if process.poll() is None:
            os.killpg(process.pid, signal.SIGKILL)
        process.communicate()
    kill_pidfile(tmp_path / "setup.pid")


def slow_setup(repo, tmp_path, then="echo ready > marker"):
    """Configure a setup that reports `started` and then blocks until `go` exists."""
    script = (
        f"echo $$ > '{tmp_path}/setup.pid'; touch '{tmp_path}/started'; "
        f"{until_exists(tmp_path / 'go')}; {then}"
    )
    (repo / ".wtsh.toml").write_text(f'setup = ["""{script}"""]\n')


def test_second_run_waits_for_the_setup(repo, tmp_path, start):
    slow_setup(repo, tmp_path)
    first, _ = start("first", until_exists(tmp_path / "second-ran"))
    wait_for((tmp_path / "started").exists)
    second, err = start("second", f"cat marker; touch '{tmp_path}/second-ran'")
    wait_for(lambda: WAITING in err.read_text())
    assert second.poll() is None
    (tmp_path / "go").touch()
    out, _ = second.communicate(timeout=20)
    assert (second.returncode, out) == (0, "ready\n")
    assert first.wait(timeout=20) == 0


def test_waiting_run_starts_over_when_the_setup_fails(repo, tmp_path, start):
    failed = tmp_path / "failed"
    script = (
        f"echo $$ > '{tmp_path}/setup.pid'; echo x >> '{tmp_path}/setups'; "
        f"[ -e '{failed}' ] && exit 0; "
        f"touch '{tmp_path}/started'; {until_exists(tmp_path / 'go')}; "
        f"touch '{failed}' partial; exit 1"
    )
    (repo / ".wtsh.toml").write_text(f'setup = ["""{script}"""]\n')
    first, _ = start("first", "true")
    wait_for((tmp_path / "started").exists)
    second, err = start("second", "test ! -e partial && echo fresh")
    wait_for(lambda: WAITING in err.read_text())
    (tmp_path / "go").touch()
    out, _ = second.communicate(timeout=20)
    assert first.wait(timeout=20) == 125
    assert (second.returncode, out) == (0, "fresh\n")
    assert (tmp_path / "setups").read_text() == "x\nx\n"


def test_waiting_run_fails_when_the_setup_is_killed(repo, tmp_path, start):
    slow_setup(repo, tmp_path)
    first, _ = start("first", "true")
    wait_for((tmp_path / "started").exists)
    second, err = start("second", "echo ran")
    wait_for(lambda: WAITING in err.read_text())
    os.killpg(first.pid, signal.SIGKILL)
    # The setup command has its own process group, which a kill -9 of wtsh leaves behind.
    os.killpg(int((tmp_path / "setup.pid").read_text()), signal.SIGKILL)
    out, _ = second.communicate(timeout=20)
    assert (second.returncode, out) == (125, "")
    assert "setup of a did not finish" in err.read_text()


def test_waiting_run_fails_when_the_rollback_fails(repo, tmp_path, start):
    slow_setup(repo, tmp_path, then='git worktree lock "$PWD"; exit 1')
    first, _ = start("first", "true")
    wait_for((tmp_path / "started").exists)
    second, err = start("second", "echo ran")
    wait_for(lambda: WAITING in err.read_text())
    (tmp_path / "go").touch()
    out, _ = second.communicate(timeout=20)
    assert first.wait(timeout=20) == 125
    assert (second.returncode, out) == (125, "")
    assert "setup of a did not finish" in err.read_text()


def test_sigint_stops_the_waiting_run_only(repo, tmp_path, start):
    slow_setup(repo, tmp_path)
    first, _ = start("first", "cat marker")
    wait_for((tmp_path / "started").exists)
    second, err = start("second", "echo ran")
    wait_for(lambda: WAITING in err.read_text())
    second.send_signal(signal.SIGINT)
    out, _ = second.communicate(timeout=20)
    assert (second.returncode, out) == (130, "")
    assert first.poll() is None
    (tmp_path / "go").touch()
    out, _ = first.communicate(timeout=20)
    assert (first.returncode, out) == (0, "ready\n")


def test_run_during_the_cleanup_prompt_is_busy(repo):
    results = []

    def second_run():
        results.append(wtsh(repo, "run", "-n", "a", "--", "true", timeout=10))

    run_on_pty(
        repo, ["run", "-n", "a", "--", "touch", "f"], {b"[y/N]": b"y\n"}, before_send=second_run
    )
    [result] = results
    assert result.returncode == 125
    assert "busy" in result.stderr
    assert "waiting" not in result.stderr


def test_waiting_run_reads_the_config_again(repo, tmp_path, start):
    slow_setup(repo, tmp_path, then="exit 1")
    first, _ = start("first", "true")
    wait_for((tmp_path / "started").exists)
    second, err = start("second", "cat marker")
    wait_for(lambda: WAITING in err.read_text())
    (repo / ".wtsh.toml").write_text('setup = ["echo fixed > marker"]\n')
    (tmp_path / "go").touch()
    out, _ = second.communicate(timeout=20)
    assert (second.returncode, out) == (0, "fixed\n")


def test_a_waking_waiter_does_not_block_the_repository(repo, start):
    waker = Store(discover(repo)).setup_lock("a")
    assert waker.try_shared()  # a waiter that has not closed its lock yet
    try:
        run, err = start("run", "echo ran")
        with pytest.raises(subprocess.TimeoutExpired):
            run.wait(timeout=1)
        assert wtsh(repo, "list", timeout=10).returncode == 0
        assert not (repo / ".wtsh" / "a").exists()
    finally:
        waker.close()
    out, _ = run.communicate(timeout=20)
    assert (run.returncode, out) == (0, "ran\n")
    assert WAITING not in err.read_text()


def test_later_run_refuses_a_setup_that_was_killed(repo, tmp_path, start):
    slow_setup(repo, tmp_path)
    first, _ = start("first", "true")
    wait_for((tmp_path / "started").exists)
    os.killpg(first.pid, signal.SIGKILL)
    os.killpg(int((tmp_path / "setup.pid").read_text()), signal.SIGKILL)
    first.wait(timeout=20)
    result = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "echo ran", timeout=20)
    assert (result.returncode, result.stdout) == (125, "")
    assert "setup of a did not finish" in result.stderr
    assert "wtsh remove a" in result.stderr
    listed = wtsh(repo, "list")
    rows = [line.split() for line in listed.stdout.splitlines()]
    assert any(row[:1] == ["a"] and "broken" in row for row in rows)
    assert wtsh(repo, "remove", "a").returncode == 0
    (repo / ".wtsh.toml").write_text('setup = ["true"]\n')
    again = wtsh(repo, "run", "-n", "a", "--", "sh", "-c", "echo ran", timeout=20)
    assert (again.returncode, again.stdout) == (0, "ran\n")
