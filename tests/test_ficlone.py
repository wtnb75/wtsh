"""Cloning a file with the Linux `FICLONE` ioctl."""

import errno
import fcntl
import os
import shutil
import stat
import sys

import pytest

from wtsh.config import Config, _clone_file, copy_files
from wtsh.errors import WtshError

FICLONE = getattr(fcntl, "FICLONE", 0x40049409)


class _Ioctl:
    """A stand-in for `fcntl.ioctl` that clones by copying the bytes, or fails."""

    def __init__(self, error=None):
        self.error = error
        self.requests = []

    def __call__(self, target_fd, request, source_fd):
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        os.write(target_fd, os.read(source_fd, 1 << 16))
        return 0


@pytest.fixture
def linux(monkeypatch):
    monkeypatch.setattr("wtsh.config.sys.platform", "linux")


@pytest.fixture
def dirs(tmp_path):
    src, dst = tmp_path / "src", tmp_path / "dst"
    src.mkdir()
    dst.mkdir()
    return src, dst


def _source(src, mode=0o640):
    path = src / "a.txt"
    path.write_text("content")
    os.utime(path, (1_600_000_000, 1_600_000_000.25))
    os.chmod(path, mode)
    return path


def _assert_same(copied, path, mode=0o640):
    assert copied.read_text() == "content"
    assert stat.S_IMODE(copied.stat().st_mode) == mode
    assert copied.stat().st_mtime_ns == path.stat().st_mtime_ns


def _forbid_copy2(monkeypatch):
    def unexpected_copy2(*args, **kwargs):
        raise AssertionError("copy2 must not run when FICLONE succeeds")

    monkeypatch.setattr("wtsh.config.shutil.copy2", unexpected_copy2)


def _set_xattr(path):
    if not hasattr(os, "setxattr"):
        pytest.skip("no xattr functions on this platform")
    try:
        os.setxattr(path, "user.wtsh", b"value")
    except OSError as e:
        pytest.skip(f"the filesystem takes no user xattr: {e}")


def test_copy_uses_ficlone_on_linux(dirs, linux, monkeypatch):
    src, dst = dirs
    path = _source(src)
    ioctl = _Ioctl()
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", ioctl)
    _forbid_copy2(monkeypatch)
    copy_files(src, dst, Config(copy=("a.txt",)))
    assert ioctl.requests == [FICLONE]
    _assert_same(dst / "a.txt", path)


def test_ficlone_target_is_private_until_the_mode_is_copied(dirs, linux, monkeypatch):
    """Or the content of a 0600 file could be read before `copystat` restricts the copy."""
    src, dst = dirs
    path = _source(src, mode=0o600)
    modes = []

    def ioctl(target_fd, request, source_fd):
        modes.append(stat.S_IMODE(os.fstat(target_fd).st_mode))
        return 0

    monkeypatch.setattr("wtsh.config.fcntl.ioctl", ioctl)
    previous = os.umask(0o022)
    try:
        assert _clone_file(path, dst / "a.txt") is True
    finally:
        os.umask(previous)
    assert modes == [0o600]


def test_ficlone_copies_xattrs(dirs, linux, monkeypatch):
    src, dst = dirs
    path = _source(src)
    _set_xattr(path)
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", _Ioctl())
    _forbid_copy2(monkeypatch)
    copy_files(src, dst, Config(copy=("a.txt",)))
    assert os.getxattr(dst / "a.txt", "user.wtsh") == b"value"


def test_ficlone_number_without_the_fcntl_constant(dirs, linux, monkeypatch):
    src, dst = dirs
    _source(src)
    ioctl = _Ioctl()
    monkeypatch.delattr(fcntl, "FICLONE", raising=False)
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", ioctl)
    assert _clone_file(src / "a.txt", dst / "a.txt") is True
    assert ioctl.requests == [0x40049409]


@pytest.mark.parametrize("code", [errno.EOPNOTSUPP, errno.EXDEV, errno.ENOTTY, errno.EINVAL])
def test_falls_back_to_copy2_when_ficlone_fails(dirs, linux, monkeypatch, code):
    src, dst = dirs
    path = _source(src, mode=0o444)
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", _Ioctl(OSError(code, os.strerror(code))))
    assert _clone_file(path, dst / "a.txt") is False
    assert not (dst / "a.txt").exists()
    copy_files(src, dst, Config(copy=("a.txt",)))
    _assert_same(dst / "a.txt", path, mode=0o444)


def test_interrupted_ficlone_leaves_no_file(dirs, linux, monkeypatch):
    src, dst = dirs
    path = _source(src)
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", _Ioctl(KeyboardInterrupt()))
    with pytest.raises(KeyboardInterrupt):
        _clone_file(path, dst / "a.txt")
    assert not (dst / "a.txt").exists()


def test_ficlone_keeps_an_existing_target(dirs, linux, monkeypatch):
    src, dst = dirs
    path = _source(src)
    (dst / "a.txt").write_text("old")
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", _Ioctl())
    with pytest.raises(FileExistsError):
        _clone_file(path, dst / "a.txt")
    assert (dst / "a.txt").read_text() == "old"


def test_fifo_is_not_opened_for_ficlone(dirs, linux, monkeypatch):
    src, dst = dirs
    os.mkfifo(src / "fifo")

    def unexpected_open(*args, **kwargs):
        raise AssertionError("a FIFO must not be opened: it could block forever")

    # The source is opened with the builtin `open`, the target with `os.open`.
    monkeypatch.setattr("wtsh.config.open", unexpected_open, raising=False)
    monkeypatch.setattr("wtsh.config.os.open", unexpected_open)
    monkeypatch.setattr("wtsh.config.fcntl.ioctl", _Ioctl())
    with pytest.raises(WtshError, match="named pipe"):
        copy_files(src, dst, Config(copy=("fifo",)))
    assert not (dst / "fifo").exists()


def _force_copy2(monkeypatch):
    monkeypatch.setattr("wtsh.config._clone_file", lambda src, dst: False)


@pytest.mark.parametrize("mode", [0o600, 0o644])
def test_copy2_target_is_private_until_the_mode_is_copied(dirs, monkeypatch, mode):
    """Or the content could be read before `copystat` restricts the copy."""
    src, dst = dirs
    _source(src, mode=mode)
    _force_copy2(monkeypatch)
    modes = []
    real_copystat = shutil.copystat

    def copystat(source, target, *args, **kwargs):
        modes.append(stat.S_IMODE(os.stat(target).st_mode))
        return real_copystat(source, target, *args, **kwargs)

    monkeypatch.setattr("wtsh.config.shutil.copystat", copystat)
    previous = os.umask(0o022)
    try:
        copy_files(src, dst, Config(copy=("a.txt",)))
    finally:
        os.umask(previous)
    assert modes, "copy2 must call copystat"
    assert all(m & 0o077 == 0 for m in modes), modes


def test_copy2_copies_mode_mtime_and_xattrs(dirs, monkeypatch):
    src, dst = dirs
    path = _source(src, mode=0o644)
    xattr = hasattr(os, "setxattr")
    if xattr:
        try:
            os.setxattr(path, "user.wtsh", b"value")
        except OSError:
            xattr = False
    _force_copy2(monkeypatch)
    copy_files(src, dst, Config(copy=("a.txt",)))
    _assert_same(dst / "a.txt", path, mode=0o644)
    if xattr:
        assert os.getxattr(dst / "a.txt", "user.wtsh") == b"value"


def test_copy2_keeps_an_existing_file(dirs, monkeypatch):
    src, dst = dirs
    _source(src, mode=0o644)
    _force_copy2(monkeypatch)
    (dst / "a.txt").write_text("old")
    copy_files(src, dst, Config(copy=("a.txt",)))
    assert (dst / "a.txt").read_text() == "old"


def test_copy2_keeps_an_existing_symlink(dirs, monkeypatch, tmp_path):
    src, dst = dirs
    _source(src, mode=0o644)
    _force_copy2(monkeypatch)
    outside = tmp_path / "outside"
    outside.write_text("keep")
    (dst / "a.txt").symlink_to(outside)
    copy_files(src, dst, Config(copy=("a.txt",)))
    assert (dst / "a.txt").is_symlink()
    assert os.readlink(dst / "a.txt") == str(outside)
    assert outside.read_text() == "keep"


def test_copy2_copies_a_symlink_as_a_symlink(dirs, monkeypatch):
    src, dst = dirs
    (src / "target").write_text("x")
    (src / "link").symlink_to("target")
    _force_copy2(monkeypatch)
    copy_files(src, dst, Config(copy=("link",)))
    assert (dst / "link").is_symlink()
    assert os.readlink(dst / "link") == "target"


def test_copy2_fails_on_a_fifo_and_leaves_nothing(dirs, monkeypatch):
    src, dst = dirs
    os.mkfifo(src / "fifo")
    _force_copy2(monkeypatch)
    with pytest.raises(WtshError, match="named pipe"):
        copy_files(src, dst, Config(copy=("fifo",)))
    assert not (dst / "fifo").exists()
    assert not (dst / "fifo").is_symlink()


def test_copy2_failure_removes_the_target(dirs, monkeypatch):
    src, dst = dirs
    _source(src, mode=0o644)
    _force_copy2(monkeypatch)

    def failing_copyfile(source, target, *args, **kwargs):
        assert target == dst / "a.txt"
        assert (dst / "a.txt").exists()
        raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))

    monkeypatch.setattr("wtsh.config.shutil.copyfile", failing_copyfile)
    with pytest.raises(WtshError):
        copy_files(src, dst, Config(copy=("a.txt",)))
    assert not (dst / "a.txt").exists()


def test_copy2_failure_after_creating_the_target_removes_it(dirs, monkeypatch):
    """`fchmod` or `close` failing must not leave the empty target behind."""
    src, dst = dirs
    _source(src, mode=0o644)
    _force_copy2(monkeypatch)

    def failing_fchmod(fd, mode):
        raise OSError(errno.EIO, os.strerror(errno.EIO))

    monkeypatch.setattr("wtsh.config.os.fchmod", failing_fchmod)
    with pytest.raises(WtshError):
        copy_files(src, dst, Config(copy=("a.txt",)))
    assert not (dst / "a.txt").exists()


def test_copy2_succeeds_under_a_restrictive_umask(dirs, monkeypatch):
    src, dst = dirs
    path = _source(src, mode=0o640)
    _force_copy2(monkeypatch)
    previous = os.umask(0o277)
    try:
        copy_files(src, dst, Config(copy=("a.txt",)))
    finally:
        os.umask(previous)
    _assert_same(dst / "a.txt", path, mode=0o640)


def _supports_ficlone(directory):
    """Asked with a raw ioctl, so that a broken `_clone_file` cannot skip the test."""
    with open(directory / "probe", "wb") as source:
        source.write(b"probe")
    with open(directory / "probe", "rb") as source, open(directory / "probe2", "wb") as target:
        try:
            fcntl.ioctl(target.fileno(), FICLONE, source.fileno())
        except OSError:
            return False
    return True


@pytest.mark.skipif(sys.platform != "linux", reason="FICLONE is Linux only")
def test_clones_a_real_file_with_ficlone(dirs, tmp_path, monkeypatch):
    if not _supports_ficlone(tmp_path):
        pytest.skip("the filesystem does not support FICLONE")
    src, dst = dirs
    path = _source(src, mode=0o444)
    xattr = False
    if hasattr(os, "setxattr"):
        os.chmod(path, 0o644)
        os.setxattr(path, "user.wtsh", b"value")
        os.chmod(path, 0o444)
        xattr = True
    _forbid_copy2(monkeypatch)
    copy_files(src, dst, Config(copy=("a.txt",)))
    _assert_same(dst / "a.txt", path, mode=0o444)
    assert (dst / "a.txt").stat().st_ino != path.stat().st_ino
    if xattr:
        assert os.getxattr(dst / "a.txt", "user.wtsh") == b"value"
