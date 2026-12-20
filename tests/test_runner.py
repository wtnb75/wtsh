import os

from wtsh.runner import run_child, start_dir


def test_exit_code(tmp_path):
    result = run_child(["sh", "-c", "exit 3"], tmp_path, os.environ)
    assert (result.code, result.interrupted) == (3, False)


def test_signal_and_not_found(tmp_path):
    assert run_child(["sh", "-c", "kill -TERM $$"], tmp_path, os.environ).code == 143
    assert run_child(["no-such-cmd"], tmp_path, os.environ).code == 127


def test_sigterm_is_forwarded(tmp_path):
    script = 'trap "exit 7" TERM; kill -TERM $PPID; sleep 5 & wait'
    result = run_child(["sh", "-c", script], tmp_path, os.environ)
    assert (result.code, result.interrupted) == (7, True)


def test_start_dir_maps_subdirectory(tmp_path):
    top, ws = tmp_path / "top", tmp_path / "ws"
    (top / "a" / "b").mkdir(parents=True)
    (ws / "a" / "b").mkdir(parents=True)
    assert start_dir(top, top / "a" / "b", ws) == ws / "a" / "b"


def test_start_dir_falls_back_to_root(tmp_path):
    top, ws = tmp_path / "top", tmp_path / "ws"
    (top / "a").mkdir(parents=True)
    ws.mkdir()
    assert start_dir(top, top / "a", ws) == ws
    assert start_dir(top, tmp_path, ws) == ws
