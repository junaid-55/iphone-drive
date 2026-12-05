"""The read-only FUSE filesystem (WinFsp on Windows, libfuse on Linux)."""

import errno
import itertools
import logging
import os
import stat
import threading
import time

from fuse import FuseOSError, Operations

from .backend import DeviceGone

log = logging.getLogger(__name__)

WRITE_FLAGS = os.O_WRONLY | os.O_RDWR | os.O_APPEND | os.O_CREAT | os.O_TRUNC
MODES = {"dir": stat.S_IFDIR | 0o555, "file": stat.S_IFREG | 0o444, "link": stat.S_IFLNK | 0o777}
# Linux only: on Windows the files deliberately stay owned by nobody (see mount.py).
OWNER = {"st_uid": os.getuid(), "st_gid": os.getgid()} if hasattr(os, "getuid") else {}


class _Handle:
    def __init__(self, remote, size: int):
        self.remote = remote
        self.size = size
        self.lock = threading.Lock()
        self.buf_start = 0
        self.buf = b""


class ReadOnlyFS(Operations):
    """Every write-type operation falls through to fusepy's default, which returns EROFS."""

    def __init__(self, backend, cache_ttl: float = 10.0, readahead: int = 1 << 20):
        self.backend = backend
        self.cache_ttl = cache_ttl
        self.readahead = readahead
        self.on_ready = None
        self._attrs: dict[str, tuple[float, dict | None]] = {}
        self._dirs: dict[str, tuple[float, list[str]]] = {}
        self._handles: dict[int, _Handle] = {}
        self._ids = itertools.count(1)
        self._lock = threading.Lock()

    def _guard(self, fn, *args):
        try:
            return fn(*args)
        except FileNotFoundError:
            raise FuseOSError(errno.ENOENT)
        except NotADirectoryError:
            raise FuseOSError(errno.ENOTDIR)
        except DeviceGone as e:
            log.error("device gone: %s", e)
            raise FuseOSError(errno.EIO)
        except FuseOSError:
            raise
        except Exception:
            log.exception("%s%r failed", getattr(fn, "__name__", fn), args)
            raise FuseOSError(errno.EIO)

    def _stat(self, path: str) -> dict:
        now = time.monotonic()
        cached = self._attrs.get(path)
        if cached and now - cached[0] < self.cache_ttl:
            st = cached[1]
        else:
            try:
                st = self._guard(self.backend.stat, path)
            except FuseOSError as e:
                if e.errno != errno.ENOENT:
                    raise
                st = None  # cache misses too: Explorer probes desktop.ini etc. constantly
            self._attrs[path] = (now, st)
        if st is None:
            raise FuseOSError(errno.ENOENT)
        return st

    def init(self, path):
        if self.on_ready:
            self.on_ready()

    def getattr(self, path, fh=None):
        st = self._stat(path)
        return {
            **OWNER,
            "st_mode": MODES[st["kind"]],
            "st_nlink": 2 if st["kind"] == "dir" else 1,
            "st_size": st["size"],
            "st_mtime": st["mtime"],
            "st_atime": st["mtime"],
            "st_ctime": st["mtime"],
            "st_birthtime": st["birthtime"],
        }

    def readdir(self, path, fh):
        now = time.monotonic()
        cached = self._dirs.get(path)
        if cached and now - cached[0] < self.cache_ttl:
            names = cached[1]
        else:
            names = self._guard(self.backend.listdir, path)
            self._dirs[path] = (now, names)
        return [".", ".."] + names

    def readlink(self, path):
        return self._guard(self.backend.readlink, path)

    def open(self, path, flags):
        if flags & WRITE_FLAGS:
            raise FuseOSError(errno.EROFS)
        st = self._stat(path)
        if st["kind"] == "dir":
            raise FuseOSError(errno.EISDIR)
        remote = self._guard(self.backend.open, path)
        with self._lock:
            fh = next(self._ids)
            self._handles[fh] = _Handle(remote, st["size"])
        return fh

    def read(self, path, size, offset, fh):
        h = self._handles.get(fh)
        if h is None:
            raise FuseOSError(errno.EBADF)
        size = max(0, min(size, h.size - offset))
        if size == 0:
            return b""
        with h.lock:
            start = offset - h.buf_start
            if 0 <= start and offset + size <= h.buf_start + len(h.buf):
                return h.buf[start:start + size]
            # Fetch a bigger block than asked so sequential copies need fewer round trips.
            want = min(max(size, self.readahead), h.size - offset)
            data = self._guard(self.backend.read, h.remote, offset, want)
            h.buf_start, h.buf = offset, data
            return data[:size]

    def release(self, path, fh):
        with self._lock:
            h = self._handles.pop(fh, None)
        if h is not None:
            self._guard(self.backend.close, h.remote)
        return 0

    def statfs(self, path):
        info = self._guard(self.backend.statfs)
        block = info["block"] or 4096
        return {
            "f_bsize": block,
            "f_frsize": block,
            "f_blocks": info["total"] // block,
            "f_bfree": info["free"] // block,
            "f_bavail": info["free"] // block,
            "f_namemax": 255,
        }
