"""Where the files come from: the iPhone over AFC, or a local folder (used by the self-test).

Both backends expose the same small read-only interface. Stats are plain dicts with
``kind`` ("dir", "file" or "link"), ``size``, ``mtime`` and ``birthtime`` (epoch seconds).
Missing paths raise FileNotFoundError; a lost connection raises DeviceGone.
"""

import os
import stat as stat_mod
import threading

from .bridge import LoopThread

# How long a single request to the phone may take before we treat it as gone.
REQUEST_TIMEOUT = 30.0


class DeviceGone(OSError):
    """The iPhone was unplugged, locked out, or stopped answering."""


class LocalBackend:
    """Serves a folder on disk. Lets the mount be tested without a phone."""

    def __init__(self, root: str):
        self.root = os.path.abspath(root)
        self.name = os.path.basename(self.root) or "Local"

    def _real(self, path: str) -> str:
        return os.path.join(self.root, path.lstrip("/"))

    def stat(self, path: str) -> dict:
        st = os.lstat(self._real(path))
        if stat_mod.S_ISDIR(st.st_mode):
            kind = "dir"
        elif stat_mod.S_ISLNK(st.st_mode):
            kind = "link"
        else:
            kind = "file"
        birth = getattr(st, "st_birthtime", st.st_ctime)
        return {"kind": kind, "size": st.st_size, "mtime": st.st_mtime, "birthtime": birth}

    def listdir(self, path: str) -> list[str]:
        return os.listdir(self._real(path))

    def readlink(self, path: str) -> str:
        return os.readlink(self._real(path))

    def open(self, path: str):
        return open(self._real(path), "rb")

    def read(self, handle, offset: int, size: int) -> bytes:
        handle.seek(offset)
        return handle.read(size)

    def close(self, handle) -> None:
        handle.close()

    def statfs(self) -> dict:
        if hasattr(os, "statvfs"):
            st = os.statvfs(self.root)
            return {"total": st.f_blocks * st.f_frsize, "free": st.f_bavail * st.f_frsize, "block": st.f_frsize}
        import shutil
        usage = shutil.disk_usage(self.root)
        return {"total": usage.total, "free": usage.free, "block": 4096}

    def ping(self) -> None:
        if not os.path.isdir(self.root):
            raise DeviceGone("folder disappeared")

    def disconnect(self) -> None:
        pass


class AfcBackend:
    """Serves the iPhone's media partition (DCIM, etc.) through Apple File Conduit."""

    def __init__(self, udid: str | None = None, pair_timeout: float = 120.0):
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.services.afc import AfcService

        self._loop = LoopThread("afc")
        self._lock = threading.Lock()
        try:
            self.lockdown = self._loop.run(
                create_using_usbmux(serial=udid, autopair=True, pair_timeout=pair_timeout),
                pair_timeout + REQUEST_TIMEOUT,
            )
            self.afc = AfcService(self.lockdown)
            self._loop.run(self.afc.__aenter__(), REQUEST_TIMEOUT)
        except Exception:
            self._loop.stop()
            raise
        info = self.lockdown.short_info
        self.udid = info.get("UniqueDeviceID") or udid
        self.name = info.get("DeviceName") or "iPhone"
        self.model = info.get("ProductType") or ""
        self.ios = info.get("ProductVersion") or ""

    def _call(self, coro):
        from pymobiledevice3.exceptions import AfcFileNotFoundError, ConnectionTerminatedError

        try:
            return self._loop.run(coro, REQUEST_TIMEOUT)
        except AfcFileNotFoundError as e:
            raise FileNotFoundError(str(e)) from e
        except (ConnectionTerminatedError, ConnectionError, TimeoutError, EOFError) as e:
            raise DeviceGone(str(e) or type(e).__name__) from e

    def stat(self, path: str) -> dict:
        st = self._call(self.afc.stat(path))
        kind = {"S_IFDIR": "dir", "S_IFLNK": "link"}.get(st.get("st_ifmt"), "file")
        mtime = st["st_mtime"].timestamp()
        birth = st["st_birthtime"].timestamp() if "st_birthtime" in st else mtime
        out = {"kind": kind, "size": st["st_size"], "mtime": mtime, "birthtime": birth}
        if kind == "link":
            out["target"] = st.get("LinkTarget", "")
        return out

    def listdir(self, path: str) -> list[str]:
        return self._call(self.afc.listdir(path))

    def readlink(self, path: str) -> str:
        return self.stat(path).get("target", "")

    def open(self, path: str):
        # Always "r": the phone itself refuses writes on a read-only handle.
        return {"fd": self._call(self.afc.fopen(path, "r")), "lock": threading.Lock()}

    def read(self, handle, offset: int, size: int) -> bytes:
        # Seek and read must not interleave with another reader of the same handle.
        with handle["lock"]:
            self._call(self.afc.fseek(handle["fd"], offset))
            return self._call(self.afc.fread(handle["fd"], size))

    def close(self, handle) -> None:
        try:
            self._call(self.afc.fclose(handle["fd"]))
        except DeviceGone:
            pass

    def statfs(self) -> dict:
        info = self._call(self.afc.get_device_info())
        return {
            "total": int(info.get("FSTotalBytes", 0)),
            "free": int(info.get("FSFreeBytes", 0)),
            "block": int(info.get("FSBlockSize", 4096)),
        }

    def ping(self) -> None:
        self.statfs()

    def disconnect(self) -> None:
        try:
            self._loop.run(self.afc.aclose(), 5)
            self._loop.run(self.lockdown.close(), 5)
        except Exception:
            pass
        self._loop.stop()
