"""Mount a backend and keep it mounted until killed or the phone goes away.

Runs as its own process (``iPhoneDrive.exe mount X:``) so the GUI can unmount by
terminating it: WinFsp removes the drive as soon as the owning process exits.
Progress is reported to the parent as single lines on stdout:
``STATUS <text>``, ``DEVICE <name>|<model>|<ios>``, ``READY <mountpoint>``, ``ERROR <text>``.
"""

import logging
import os
import sys
import threading
import time

from . import APP_NAME
from .backend import AfcBackend, DeviceGone, LocalBackend
from .prereqs import IS_WINDOWS, log_dir, unmount_linux

log = logging.getLogger(__name__)

PING_INTERVAL = 5.0


def emit(kind: str, text: str = "") -> None:
    if sys.stdout is None:
        return
    try:
        print(f"{kind} {text}".rstrip(), flush=True)
    except OSError:
        pass


def _setup_logging() -> None:
    logging.basicConfig(
        filename=os.path.join(log_dir(), "mount.log"),
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
    )


def _exit_when_gone(backend, mountpoint: str) -> None:
    """Drop the mount if the phone stops answering, instead of leaving a dead drive."""
    while True:
        time.sleep(PING_INTERVAL)
        try:
            backend.ping()
        except DeviceGone as e:
            log.warning("device gone, unmounting: %s", e)
            emit("ERROR", "iPhone disconnected")
            break
        except Exception:
            log.exception("ping failed")
    if not IS_WINDOWS:
        unmount_linux(mountpoint, lazy=True)
    os._exit(3)


def _announce_when_visible(mountpoint: str, timeout: float = 20.0) -> None:
    """FUSE's init runs before WinFsp attaches the drive letter; wait for the drive itself."""
    root = mountpoint + "\\" if IS_WINDOWS else mountpoint
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if os.path.isdir(root) and (IS_WINDOWS or os.path.ismount(root)):
            emit("READY", mountpoint)
            return
        time.sleep(0.1)
    log.error("%s did not appear within %ss", root, timeout)
    emit("ERROR", f"{mountpoint} did not appear")


def mount(mountpoint: str, udid: str | None = None, folder: str | None = None) -> int:
    _setup_logging()
    try:
        from fuse import FUSE
    except (EnvironmentError, ImportError) as e:
        emit("ERROR", "WinFsp is not installed" if IS_WINDOWS else f"FUSE unavailable: {e}")
        return 2
    from .fs import ReadOnlyFS

    if folder:
        backend = LocalBackend(folder)
        volname = backend.name
    else:
        emit("STATUS", "Connecting - if your iPhone asks, unlock it and tap Trust")
        try:
            backend = AfcBackend(udid)
        except Exception as e:
            log.exception("connect failed")
            emit("ERROR", _friendly(e))
            return 1
        emit("DEVICE", f"{backend.name}|{backend.model}|{backend.ios}")
        volname = backend.name

    fs = ReadOnlyFS(backend)
    fs.on_ready = lambda: threading.Thread(target=_announce_when_visible, args=(mountpoint,), daemon=True).start()
    threading.Thread(target=_exit_when_gone, args=(backend, mountpoint), daemon=True).start()

    if IS_WINDOWS:
        # No uid=-1: Windows gives a file's owner DELETE regardless of mode bits, and a
        # refused delete then only surfaces at cleanup, where errors are swallowed. As
        # "other", the user gets just the read-only bits and Explorer refuses up front.
        opts = {"volname": volname[:32], "FileSystemName": "FUSE-iPhone"}
    else:
        opts = {"ro": True, "fsname": "iphone-drive", "subtype": "iphone"}
    log.info("mounting %s at %s", volname, mountpoint)
    emit("STATUS", f"Mounting {volname} as {mountpoint}")
    try:
        FUSE(fs, mountpoint, foreground=True, nothreads=False, **opts)
    except Exception as e:
        log.exception("mount failed")
        emit("ERROR", f"Mount failed: {e}")
        return 1
    finally:
        backend.disconnect()
    return 0


def _friendly(e: Exception) -> str:
    name = type(e).__name__
    if name == "ConnectionFailedToUsbmuxdError":
        return "Apple device driver is not running - install Apple Devices or iTunes"
    if name in ("NoDeviceConnectedError", "DeviceNotFoundError"):
        return "No iPhone found - plug it in and unlock it"
    if name in ("PasswordRequiredError", "NotPairedError"):
        return "Unlock your iPhone, then try again"
    if name == "UserDeniedPairingError":
        return "Trust was declined on the iPhone - unplug, replug and tap Trust"
    if name in ("PairingDialogResponsePendingError", "TimeoutError"):
        return "No answer to the Trust prompt on the iPhone - try again"
    return f"{APP_NAME} could not connect: {e or name}"
