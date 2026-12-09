"""Persisted client state: the DeviceId and the login session.

The DeviceId is one random UUID generated once and sent on every call
(spec section 7). The session file holds the token and the account list so
that a new process can reuse a token that is still inside its 30 minutes.
Both files are readable by their owner only and replaced atomically.
"""

from __future__ import annotations

import contextlib
import json
import os
import tempfile
import time
import uuid
from collections.abc import Callable
from pathlib import Path

from .constants import DEFAULT_DEVICE_ID_PATH, DEFAULT_SESSION_PATH
from .errors import StorageError

__all__ = ["DeviceIdStore", "FileLock", "SessionStore"]

# A lock left behind by a process that was killed is taken over after this long.
_LOCK_STALE_SECONDS = 60.0
_LOCK_WAIT_SECONDS = 60.0


def _expand(path: str | os.PathLike[str]) -> Path:
    return Path(path).expanduser()


def _write_private(path: Path, text: str) -> None:
    """Write ``text`` so that only the owner can read it, replacing ``path`` atomically."""
    try:
        _replace_private(path, text)
    except OSError as exc:
        raise StorageError("cannot write", path=str(path), reason=exc) from exc


def _replace_private(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    handle, temporary = tempfile.mkstemp(dir=path.parent, prefix=path.name + ".", suffix=".tmp")
    try:
        with os.fdopen(handle, "w", encoding="utf-8") as stream:
            os.chmod(temporary, 0o600)
            stream.write(text)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(temporary)
        raise


def _read_or_none(path: Path) -> str | None:
    """The text of ``path``, or None if there is no such file."""
    try:
        return path.read_text(encoding="utf-8")
    except FileNotFoundError:
        return None
    except OSError as exc:
        raise StorageError("cannot read", path=str(path), reason=exc) from exc


def _ignored(operation: Callable[[], object]) -> None:
    """Run ``operation`` and ignore a failure: its result does not matter."""
    with contextlib.suppress(OSError):
        operation()


class DeviceIdStore:
    """The persisted ``DeviceId``: read it if present, otherwise create and store it."""

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_DEVICE_ID_PATH) -> None:
        self.path = _expand(path)

    def load(self) -> str | None:
        """Return the stored DeviceId, or None if there is none yet.

        A file that exists but cannot be read raises :class:`StorageError`:
        silently replacing it would present a new device to the bank.
        """
        value = _read_or_none(self.path)
        if value is None:
            return None
        return value.strip() or None

    def get_or_create(self) -> str:
        """Return the stored DeviceId, creating and storing a new UUID if there is none."""
        existing = self.load()
        if existing:
            return existing
        device_id = str(uuid.uuid4())
        self.save(device_id)
        return device_id

    def save(self, device_id: str) -> None:
        _write_private(self.path, device_id + "\n")


class SessionStore:
    """The stored login: token, its owner and expiry, and the accounts returned with it."""

    def __init__(self, path: str | os.PathLike[str] = DEFAULT_SESSION_PATH) -> None:
        self.path = _expand(path)

    def load(self) -> dict[str, object] | None:
        """Return the stored session as a plain dict, or None if missing or unreadable."""
        try:
            data = json.loads(self.path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            # A session that cannot be read is not an error: the client logs in.
            return None
        return data if isinstance(data, dict) else None

    def save(self, session: object) -> None:
        _write_private(self.path, json.dumps(session))

    def clear(self) -> None:
        _ignored(lambda: self.path.unlink())


class FileLock:
    """Blocking advisory lock held between processes, released with the process.

    On POSIX it is an ``flock`` on a ``.lock`` file beside the state file;
    the kernel releases it when the process exits, so a crash leaves nothing
    behind. Elsewhere it falls back to a lock file created with ``O_EXCL``;
    one left behind by a crash is taken over after ``_LOCK_STALE_SECONDS``.
    """

    def __init__(self, path: str | os.PathLike[str], *, wait: float = _LOCK_WAIT_SECONDS) -> None:
        target = _expand(path)
        self.path = target.with_name(target.name + ".lock")
        self.wait = wait
        self._fd: int | None = None

    def __enter__(self) -> FileLock:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        try:
            import fcntl
        except ImportError:
            self._acquire_exclusive_file()
            return self
        fd = os.open(self.path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
        except BaseException:
            os.close(fd)
            raise
        self._fd = fd
        return self

    def __exit__(self, *exc_info: object) -> None:
        if self._fd is not None:
            # Closing the descriptor releases the flock. The file itself stays:
            # unlinking it would let two processes lock two different inodes.
            os.close(self._fd)
            self._fd = None
            return None
        with contextlib.suppress(OSError):
            self.path.unlink()
        return None

    def _acquire_exclusive_file(self) -> None:
        deadline = time.monotonic() + self.wait
        while True:
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600)
            except FileExistsError:
                if self._take_over_stale():
                    continue
                if time.monotonic() >= deadline:
                    raise
                time.sleep(0.05)
                continue
            os.close(fd)
            return

    def _take_over_stale(self) -> bool:
        try:
            stale = time.time() - self.path.stat().st_mtime > _LOCK_STALE_SECONDS
        except OSError:
            return False
        if not stale:
            return False
        with contextlib.suppress(OSError):
            self.path.unlink()
        return True
