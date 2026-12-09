"""Tests for the on-disk state: DeviceId, session file and the cross-process lock."""

from __future__ import annotations

import multiprocessing
import os
import stat
import sys
import time
from pathlib import Path

import pytest

from tejaratapi.storage import DeviceIdStore, FileLock, SessionStore


def test_device_id_store_creates_an_owner_only_file(tmp_path: Path) -> None:
    store = DeviceIdStore(tmp_path / "device-id")
    device_id = store.get_or_create()
    assert store.path.read_text() == device_id + "\n"
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    assert store.get_or_create() == device_id
    assert DeviceIdStore(tmp_path / "device-id").load() == device_id


def test_device_id_store_keeps_the_file_of_the_test_scripts(tmp_path: Path) -> None:
    """The working scripts write the bare UUID; it is read and never rewritten."""
    path = tmp_path / "device-id"
    path.write_text("  6f1a4c8e-0000-4000-8000-000000000000  \n")
    store = DeviceIdStore(path)
    assert store.load() == "6f1a4c8e-0000-4000-8000-000000000000"
    assert store.get_or_create() == "6f1a4c8e-0000-4000-8000-000000000000"
    assert path.read_text() == "  6f1a4c8e-0000-4000-8000-000000000000  \n"


def test_device_id_store_returns_none_when_missing(tmp_path: Path) -> None:
    assert DeviceIdStore(tmp_path / "absent").load() is None


def test_device_id_store_expands_the_home_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("HOME", str(tmp_path))
    store = DeviceIdStore()
    assert store.path == tmp_path / ".tejarat-device-id"
    assert DeviceIdStore("~/.tejarat-device-id").path == store.path


def test_session_store_round_trip(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "session.json")
    assert store.load() is None
    store.save({"token": "abc", "accounts": [{"accountNumber": "1"}]})
    assert store.load() == {"token": "abc", "accounts": [{"accountNumber": "1"}]}
    assert stat.S_IMODE(store.path.stat().st_mode) == 0o600
    store.clear()
    assert store.load() is None
    store.clear()  # clearing twice is fine


def test_session_store_ignores_a_corrupt_file(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "session.json")
    store.path.write_text("not json")
    assert store.load() is None
    store.path.write_text('["a list"]')
    assert store.load() is None


def test_session_store_refuses_a_directory(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "session.json")
    store.path.mkdir()
    assert store.load() is None


def test_write_leaves_no_temporary_files(tmp_path: Path) -> None:
    store = SessionStore(tmp_path / "nested" / "session.json")
    store.save({"a": 1})
    store.save({"a": 2})
    assert sorted(path.name for path in store.path.parent.iterdir()) == ["session.json"]


def test_file_lock_is_exclusive_between_processes(tmp_path: Path) -> None:
    """A second process must wait until the first one leaves the lock."""
    target = tmp_path / "session.json"
    timeline = tmp_path / "timeline"
    holder = multiprocessing.Process(target=_hold_lock, args=(str(target), str(timeline)))
    holder.start()
    deadline = time.monotonic() + 10
    while not timeline.exists():
        assert time.monotonic() < deadline, "the holder never took the lock"
        time.sleep(0.02)
    started = time.monotonic()
    with FileLock(target):
        waited = time.monotonic() - started
    holder.join(timeout=10)
    assert waited >= 0.4, f"the lock did not wait for the holder (waited {waited:.2f}s)"


def _hold_lock(target: str, timeline: str) -> None:
    with FileLock(target):
        Path(timeline).write_text("held")
        time.sleep(0.6)


def test_file_lock_is_released_when_the_holder_dies(tmp_path: Path) -> None:
    """A killed process must not leave the lock taken."""
    target = tmp_path / "session.json"
    ready = tmp_path / "ready"
    holder = multiprocessing.Process(target=_hold_until_killed, args=(str(target), str(ready)))
    holder.start()
    deadline = time.monotonic() + 10
    while not ready.exists():
        assert time.monotonic() < deadline, "the holder never took the lock"
        time.sleep(0.02)
    holder.kill()
    holder.join(timeout=10)
    started = time.monotonic()
    with FileLock(target):
        waited = time.monotonic() - started
    assert waited < 5


def _hold_until_killed(target: str, ready: str) -> None:
    with FileLock(target):
        Path(ready).write_text("held")
        time.sleep(60)


def test_file_lock_can_be_taken_again_in_the_same_process(tmp_path: Path) -> None:
    target = tmp_path / "session.json"
    for _ in range(3):
        with FileLock(target):
            pass


def test_file_lock_file_is_owner_only(tmp_path: Path) -> None:
    target = tmp_path / "session.json"
    with FileLock(target):
        assert stat.S_IMODE((tmp_path / "session.json.lock").stat().st_mode) == 0o600


def test_file_lock_works_when_the_directory_is_missing(tmp_path: Path) -> None:
    with FileLock(tmp_path / "a" / "b" / "session.json"):
        pass


@pytest.mark.skipif(sys.platform == "win32", reason="fallback path is POSIX-irrelevant")
def test_stale_lock_file_is_taken_over(tmp_path: Path) -> None:
    """On the O_EXCL fallback a lock left by a crash expires after 60 seconds."""
    from tejaratapi import storage

    target = tmp_path / "session.json"
    lock = tmp_path / "session.json.lock"
    lock.touch()
    old = time.time() - 120
    os.utime(lock, (old, old))
    with storage.FileLock(target):
        pass


def test_fresh_lock_file_is_not_taken_over(tmp_path: Path) -> None:
    from tejaratapi import storage

    target = tmp_path / "session.json"
    (tmp_path / "session.json.lock").touch()
    lock = storage.FileLock(target, wait=0.0)
    with pytest.raises(FileExistsError):
        lock._acquire_exclusive_file()


def test_unwritable_device_id_path_raises_storage_error(tmp_path: Path) -> None:
    """A state file that cannot be created is a clear error, not a bare OSError."""
    from tejaratapi import StorageError

    blocker = tmp_path / "blocker"
    blocker.write_text("a file where the directory should be")
    store = DeviceIdStore(blocker / "device-id")
    with pytest.raises(StorageError) as info:
        store.get_or_create()
    assert info.value.path == str(store.path)
    assert isinstance(info.value.reason, OSError)
    assert str(store.path) in str(info.value)


def test_unreadable_device_id_raises_storage_error(tmp_path: Path) -> None:
    """An existing but unreadable file must not silently become a new device."""
    from tejaratapi import StorageError

    store = DeviceIdStore(tmp_path / "device-id")
    store.path.write_text("kept-id\n")
    store.path.chmod(0o000)
    if os.access(store.path, os.R_OK):  # running as root: cannot be tested
        pytest.skip("file is readable despite mode 000")
    with pytest.raises(StorageError) as info:
        store.load()
    assert info.value.path == str(store.path)
    assert "cannot read" in str(info.value)


def test_storage_error_is_a_tejarat_error() -> None:
    from tejaratapi import StorageError, TejaratError

    assert issubclass(StorageError, TejaratError)
