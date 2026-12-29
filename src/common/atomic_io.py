"""
Crash-safe JSON persistence helpers.

State files (open positions, order book, trade ledger, RMS state, GTT registry) must never
be left half-written: a truncated ``active_positions_*.json`` makes the agent believe it
holds no positions while the broker still does.

``atomic_write_json`` writes to a unique temp file in the *same directory*, flushes and
fsyncs it, then ``os.replace``s it over the target (atomic on POSIX and Windows).
``load_json_state`` distinguishes "file missing" (fresh start) from "file present but
unreadable" (raises ``StateFileCorruptError`` so callers can fail closed).
"""

import json
import os
import tempfile
import time
from pathlib import Path
from typing import Any


class StateFileCorruptError(RuntimeError):
    """Raised when a state file exists but cannot be parsed or has the wrong shape."""


def atomic_write_json(
    path: str | os.PathLike[str],
    data: Any,
    *,
    indent: int | None = 2,
    default: Any = str,
) -> None:
    """
    Atomically replaces ``path`` with the JSON encoding of ``data``.

    Serialization happens before the target is touched, so an unserializable payload
    leaves the existing file intact. Raises on any I/O failure; callers decide whether to
    swallow it.
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = json.dumps(data, indent=indent, default=default)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
    tmp_path = Path(tmp_name)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_path, target)
    except BaseException:
        tmp_path.unlink(missing_ok=True)
        raise
    _fsync_dir(target.parent)


def _fsync_dir(directory: Path) -> None:
    """Best-effort fsync of the containing directory so the rename itself is durable."""
    try:
        dir_fd = os.open(directory, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(dir_fd)
    except OSError:
        pass
    finally:
        os.close(dir_fd)


def load_json_state(
    path: str | os.PathLike[str],
    *,
    expected_type: type | tuple[type, ...],
    default_factory: Any,
) -> Any:
    """
    Loads a JSON state file.

    - Missing file  -> ``default_factory()`` (legitimate fresh start).
    - Present but unparseable, empty, or not an ``expected_type`` -> ``StateFileCorruptError``.
    """
    target = Path(path)
    if not target.exists():
        return default_factory()
    try:
        with open(target, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError) as e:
        raise StateFileCorruptError(f"{target.name} is unreadable: {e}") from e
    if not isinstance(data, expected_type):
        raise StateFileCorruptError(
            f"{target.name} has unexpected content type {type(data).__name__}"
        )
    return data


def quarantine_corrupt_file(path: str | os.PathLike[str]) -> Path | None:
    """
    Renames a corrupt state file to ``<name>.corrupt-<epoch>`` so it is preserved for
    inspection and can never be overwritten by a fresh start. Returns the new path.
    """
    target = Path(path)
    if not target.exists():
        return None
    dest = target.with_name(f"{target.name}.corrupt-{int(time.time())}")
    try:
        os.replace(target, dest)
    except OSError:
        return None
    return dest
