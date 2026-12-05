"""What Windows needs before an iPhone can be mounted, and how to get it.

* Apple's device driver and its usbmuxd service (port 27015) - comes with the
  "Apple Devices" app from the Microsoft Store, or iTunes.
* WinFsp, the user-mode filesystem driver that provides the drive letter.
"""

import json
import os
import shutil
import socket
import string
import subprocess
import sys
import tempfile
import urllib.request
import webbrowser

IS_WINDOWS = sys.platform == "win32"

APPLE_DEVICES_STORE = "ms-windows-store://pdp/?ProductId=9NP83LWLPZ9K"
APPLE_DEVICES_WEB = "https://apps.microsoft.com/detail/9NP83LWLPZ9K"
WINFSP_RELEASES = "https://api.github.com/repos/winfsp/winfsp/releases/latest"


def log_dir() -> str:
    base = os.environ.get("LOCALAPPDATA") if IS_WINDOWS else os.path.expanduser("~/.cache")
    path = os.path.join(base or tempfile.gettempdir(), "iPhoneDrive")
    os.makedirs(path, exist_ok=True)
    return path


def apple_driver_running() -> bool:
    """True when Apple's usbmuxd answers, i.e. iPhones can be reached at all."""
    if not IS_WINDOWS:
        return os.path.exists("/var/run/usbmuxd")
    try:
        with socket.create_connection(("127.0.0.1", 27015), timeout=1):
            return True
    except OSError:
        return False


def winfsp_dll() -> str | None:
    if not IS_WINDOWS:
        return None
    import winreg

    try:
        key = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WinFsp", 0,
                             winreg.KEY_READ | winreg.KEY_WOW64_32KEY)
        install_dir, _ = winreg.QueryValueEx(key, "InstallDir")
    except OSError:
        return None
    dll = os.path.join(install_dir, "bin", "winfsp-x64.dll")
    return dll if os.path.exists(dll) else None


def winfsp_installed() -> bool:
    return winfsp_dll() is not None if IS_WINDOWS else True


def open_apple_devices_store() -> None:
    try:
        os.startfile(APPLE_DEVICES_STORE)
    except OSError:
        webbrowser.open(APPLE_DEVICES_WEB)


def install_winfsp() -> None:
    """Download the latest official WinFsp installer and run it (asks for admin)."""
    req = urllib.request.Request(WINFSP_RELEASES, headers={"Accept": "application/vnd.github+json"})
    with urllib.request.urlopen(req, timeout=30) as resp:
        release = json.load(resp)
    asset = next(a for a in release["assets"] if a["name"].endswith(".msi"))
    msi = os.path.join(tempfile.gettempdir(), asset["name"])
    urllib.request.urlretrieve(asset["browser_download_url"], msi)
    command = f"Start-Process msiexec.exe -Verb RunAs -Wait -ArgumentList '/i \"{msi}\" /passive'"
    subprocess.run(["powershell", "-NoProfile", "-Command", command], check=True,
                   creationflags=subprocess.CREATE_NO_WINDOW)
    if not winfsp_installed():
        raise RuntimeError("WinFsp setup did not finish")


def unmount_linux(mountpoint: str, lazy: bool = False) -> None:
    tool = shutil.which("fusermount") or shutil.which("fusermount3") or "fusermount"
    subprocess.run([tool, "-u", *(["-z"] if lazy else []), mountpoint], check=False)


def free_drive_letters() -> list[str]:
    if not IS_WINDOWS:
        return []
    import ctypes

    used = ctypes.windll.kernel32.GetLogicalDrives()
    letters = [c for i, c in enumerate(string.ascii_uppercase) if not used & (1 << i)]
    return [f"{c}:" for c in letters if c >= "D"]
