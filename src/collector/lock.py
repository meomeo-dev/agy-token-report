"""Cross-platform single-process advisory lock for scheduled collection."""

from __future__ import annotations

import os
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Optional


_PROCESS_GUARD = threading.Lock()
_PROCESS_PATHS = set()


class LockUnavailable(RuntimeError):
    """The lock path cannot be opened or locked by the current process."""


@dataclass
class LockHandle:
    """An owned advisory lock; releasing twice is harmless."""

    path: Path
    _file: object
    _released: bool = False

    def release(self) -> None:
        if self._released:
            return
        self._released = True
        try:
            _unlock(self._file)
        finally:
            try:
                self._file.close()
            finally:
                with _PROCESS_GUARD:
                    _PROCESS_PATHS.discard(str(self.path))

    def __enter__(self) -> "LockHandle":
        return self

    def __exit__(self, _type, _value, _traceback) -> None:
        self.release()


class AdvisoryLock:
    """Acquire a kernel-backed lock without PID or stale-time takeover."""

    def __init__(self, path: Path) -> None:
        # Normalize symlink aliases once so the in-process guard and release
        # use the same key as the kernel lock path.
        self.path = Path(path).expanduser().resolve()

    def try_acquire(self) -> Optional[LockHandle]:
        path_key = str(self.path.resolve())
        with _PROCESS_GUARD:
            if path_key in _PROCESS_PATHS:
                return None
            _PROCESS_PATHS.add(path_key)
        file_object = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            file_object = self.path.open("a+b")
            try:
                os.chmod(self.path, 0o600)
            except OSError:
                # The descriptor is still protected by the kernel lock; a
                # restrictive umask is the fallback on unusual filesystems.
                pass
            _lock_nonblocking(file_object)
            return LockHandle(self.path, file_object)
        except _LockContended:
            if file_object is not None:
                file_object.close()
            with _PROCESS_GUARD:
                _PROCESS_PATHS.discard(path_key)
            return None
        except (OSError, ValueError) as exc:
            if file_object is not None:
                file_object.close()
            with _PROCESS_GUARD:
                _PROCESS_PATHS.discard(path_key)
            raise LockUnavailable("scheduler lock unavailable") from exc


class _LockContended(Exception):
    pass


def _lock_nonblocking(file_object: object) -> None:
    if os.name == "nt":
        import msvcrt

        file_object.seek(0)
        file_object.write(b"\0")
        file_object.flush()
        try:
            msvcrt.locking(file_object.fileno(), msvcrt.LK_NBLCK, 1)
        except OSError as exc:
            if getattr(exc, "winerror", None) in (33, 36) or exc.errno in (11, 13):
                raise _LockContended() from exc
            raise
        return
    import fcntl

    try:
        fcntl.flock(file_object.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError as exc:
        raise _LockContended() from exc


def _unlock(file_object: object) -> None:
    if os.name == "nt":
        import msvcrt

        file_object.seek(0)
        try:
            msvcrt.locking(file_object.fileno(), msvcrt.LK_UNLCK, 1)
        except OSError:
            pass
        return
    import fcntl

    try:
        fcntl.flock(file_object.fileno(), fcntl.LOCK_UN)
    except OSError:
        pass
