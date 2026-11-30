"""Non-blocking advisory lock; the OS releases ownership when a process exits."""
from contextlib import contextmanager
import errno
import os
from pathlib import Path
import stat

from .paths import reject_redirect


class SessionBusy(RuntimeError):
    pass


@contextmanager
def session_lock(path: Path):
    path = path.absolute()
    reject_redirect(path.parent)
    if not path.parent.is_dir() or path.parent.resolve(strict=True) != path.parent:
        raise ValueError("Session lock directory is redirected or missing")
    reject_redirect(path)
    flags = os.O_CREAT | os.O_RDWR | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(path, flags, 0o600)
    locked = False
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise ValueError("Invalid session lock file")
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            try:
                msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
            except OSError as exc:
                if exc.errno in {errno.EACCES, errno.EAGAIN, errno.EDEADLK}:
                    raise SessionBusy("Session operation already active") from exc
                raise
        elif os.name == "posix":
            import fcntl
            try:
                fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError as exc:
                raise SessionBusy("Session operation already active") from exc
        else:
            raise RuntimeError("Session locking unavailable")
        locked = True
        yield
    finally:
        try:
            if locked and os.name == "nt":
                os.lseek(fd, 0, os.SEEK_SET)
                msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
            elif locked and os.name == "posix":
                fcntl.flock(fd, fcntl.LOCK_UN)
        finally:
            # Never unlink an advisory lock: another caller may hold the inode.
            os.close(fd)
