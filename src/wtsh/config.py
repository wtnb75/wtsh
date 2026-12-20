"""Preparation of a new worktree: `.wtsh.toml`, file copies and setup commands."""

import shutil
import subprocess
import tomllib
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

from .errors import WtshError
from .git import GIT_LOCAL_VARS, git

CONFIG_FILE = ".wtsh.toml"
INCLUDE_FILE = ".worktreeinclude"
_NEVER_COPIED = {".git", ".wtsh"}


@dataclass(frozen=True)
class Config:
    copy: tuple[str, ...] = ()
    setup: tuple[str, ...] = ()


def load_config(root: Path) -> Config:
    try:
        text = (root / CONFIG_FILE).read_text(encoding="utf-8")
        data = tomllib.loads(text)
    except FileNotFoundError:
        return Config()
    except (OSError, ValueError) as e:
        raise WtshError(f"{CONFIG_FILE}: {e}") from e
    unknown = sorted(data.keys() - {"copy", "setup"})
    if unknown:
        raise WtshError(f"{CONFIG_FILE}: unknown key: {', '.join(unknown)}")
    for key, value in data.items():
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise WtshError(f"{CONFIG_FILE}: {key} must be an array of strings")
    for pattern in data.get("copy", []):
        path = PurePosixPath(pattern)
        if not path.parts or path.is_absolute() or ".." in path.parts:
            raise WtshError(f"{CONFIG_FILE}: copy must stay inside the repository: {pattern!r}")
        for part in path.parts:
            if "**" in part and part != "**":
                raise WtshError(
                    f"{CONFIG_FILE}: copy glob must not contain ** "
                    f"except as a whole path element: {pattern!r}"
                )
    return Config(copy=tuple(data.get("copy", ())), setup=tuple(data.get("setup", ())))


def _ignored(src: Path, exclude: str) -> set[str]:
    out = git(src, "ls-files", "-z", "-o", "-i", exclude).stdout
    return {path for path in out.split("\0") if path}


def _included_files(src: Path) -> list[Path]:
    if not (src / INCLUDE_FILE).is_file():
        return []
    matched = _ignored(src, f"--exclude-from={INCLUDE_FILE}")
    paths = sorted(matched & _ignored(src, "--exclude-standard"))
    # A trailing slash marks a nested repository, which git does not look into.
    return [src / p for p in paths if not p.endswith("/")]


def _copy(src: Path, dst: Path, path: Path) -> None:
    relative = path.relative_to(src)
    if _NEVER_COPIED.intersection(relative.parts):
        return
    target = dst / relative
    for root, child in ((src, path), (dst, target)):
        if not child.parent.resolve().is_relative_to(root.resolve()):
            raise WtshError(f"refusing to copy outside the repository: {relative}")
    if path.is_dir() and not path.is_symlink():
        if target.is_symlink() or (target.exists() and not target.is_dir()):
            return
        target.mkdir(parents=True, exist_ok=True)
        for child in sorted(path.iterdir()):
            _copy(src, dst, child)
    elif not (target.exists() or target.is_symlink()):
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(path, target, follow_symlinks=False)


def copy_files(src: Path, dst: Path, config: Config) -> None:
    paths = [match for pattern in config.copy for match in sorted(src.glob(pattern))]
    try:
        for path in paths + _included_files(src):
            _copy(src, dst, path)
    except OSError as e:
        raise WtshError(f"copy failed: {e}") from e


def run_setup(dst: Path, commands: Sequence[str], env: Mapping[str, str]) -> None:
    for command in commands:
        code = subprocess.run(["sh", "-c", command], cwd=dst, env=dict(env)).returncode
        if code != 0:
            raise WtshError(f"setup command failed with status {code}: {command}")


def child_env(
    base: Mapping[str, str], *, name: str | None, path: Path, root: Path, branch: str | None
) -> dict[str, str]:
    env = {k: v for k, v in base.items() if not k.startswith("WTSH_") and k not in GIT_LOCAL_VARS}
    values = {"WTSH_NAME": name, "WTSH_PATH": path, "WTSH_ROOT": root, "WTSH_BRANCH": branch}
    env.update({k: str(v) for k, v in values.items() if v is not None})
    return env
