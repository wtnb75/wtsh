"""Logging setup: wtsh's own messages go to stderr through the standard logging module."""

import logging
import sys
from collections.abc import Mapping

ENV_VAR = "WTSH_LOG_LEVEL"
FORMAT = "%(levelname)s %(name)s: %(message)s"
_LEVELS = {
    "DEBUG": logging.DEBUG,
    "INFO": logging.INFO,
    "WARNING": logging.WARNING,
    "ERROR": logging.ERROR,
}
_BY_VERBOSITY = {1: logging.DEBUG, 0: logging.INFO, -1: logging.WARNING, -2: logging.ERROR}

_logger = logging.getLogger("wtsh")


def level_for(verbosity: int, environ: Mapping[str, str]) -> tuple[int, str | None]:
    """Return the level and a warning about the environment, if there is one.

    `verbosity` is the number of -v minus the number of -q; when it is not 0 it wins
    over WTSH_LOG_LEVEL.
    """
    if verbosity != 0:
        return _BY_VERBOSITY[max(-2, min(1, verbosity))], None
    value = environ.get(ENV_VAR)
    if value is None or not value.strip():
        return logging.INFO, None
    level = _LEVELS.get(value.strip().upper())
    if level is None:
        names = ", ".join(n.lower() for n in _LEVELS)
        return logging.INFO, f"ignoring {ENV_VAR}={value!r} (use one of: {names})"
    return level, None


def setup_logging(verbosity: int, environ: Mapping[str, str]) -> None:
    """(Re)configure the `wtsh` logger to write to the current sys.stderr."""
    for old in list(_logger.handlers):
        _logger.removeHandler(old)
    handler = logging.StreamHandler(sys.stderr)
    handler.setFormatter(logging.Formatter(FORMAT))
    _logger.addHandler(handler)
    level, problem = level_for(verbosity, environ)
    _logger.setLevel(level)
    if problem:
        logging.getLogger("wtsh.logs").warning(problem)
