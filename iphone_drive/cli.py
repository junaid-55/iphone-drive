"""Command line: no arguments opens the window; subcommands for mounting and testing."""

import argparse
import hashlib
import importlib
import os
import random
import shutil
import subprocess
import sys
import tempfile
import threading
import time

from . import __version__
from .prereqs import IS_WINDOWS, free_drive_letters, unmount_linux


def child_command(*args: str) -> list[str]:
    """Command that re-runs this program, frozen (.exe) or from source."""
    if getattr(sys, "frozen", False):
        return [sys.executable, *args]
    return [sys.executable, "-m", "iphone_drive", *args]


def spawn(*args: str) -> subprocess.Popen:
    flags = subprocess.CREATE_NO_WINDOW if IS_WINDOWS else 0
    return subprocess.Popen(child_command(*args), stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                            stdin=subprocess.DEVNULL, text=True, encoding="utf-8", errors="replace",
                            creationflags=flags)


def wait_ready(proc: subprocess.Popen, timeout: float) -> list[str]:
    """Collect the child's lines until READY/ERROR or timeout."""
    lines: list[str] = []
    done = threading.Event()

    def reader():
        for line in proc.stdout:
            lines.append(line.rstrip())
            if line.startswith(("READY", "ERROR")):
                done.set()
        done.set()

    threading.Thread(target=reader, daemon=True).start()
    done.wait(timeout)
    return lines


def _stop(proc: subprocess.Popen, mountpoint: str) -> None:
    if not IS_WINDOWS:
        unmount_linux(mountpoint)
    proc.terminate()
    try:
        proc.wait(10)
    except subprocess.TimeoutExpired:
        proc.kill()


def selftest(out: str | None) -> int:
    """Mount a generated folder read-only and check that reads work and writes are refused."""
    report: list[str] = []
    ok = True

    def check(name: str, cond: bool, detail: str = "") -> None:
        nonlocal ok
        ok &= bool(cond)
        report.append(f"{'PASS' if cond else 'FAIL'} {name} {detail}".rstrip())

    try:
        # Catches modules PyInstaller failed to bundle into the .exe.
        for module in ("pymobiledevice3.lockdown", "pymobiledevice3.services.afc", "pymobiledevice3.usbmux"):
            importlib.import_module(module)
        check("pymobiledevice3 import", True)
    except Exception as e:
        check("pymobiledevice3 import", False, repr(e))

    src = tempfile.mkdtemp(prefix="iphone-drive-src-")
    os.makedirs(os.path.join(src, "DCIM", "100APPLE"))
    blob = random.Random(7).randbytes(3 * 1024 * 1024 + 123)
    with open(os.path.join(src, "DCIM", "100APPLE", "IMG_0001.MOV"), "wb") as f:
        f.write(blob)
    with open(os.path.join(src, "DCIM", "100APPLE", "Fotoğraf ü.txt"), "w", encoding="utf-8") as f:
        f.write("hello")

    if IS_WINDOWS:
        mp = free_drive_letters()[-1]
        root = mp + "\\"
    else:
        mp = root = tempfile.mkdtemp(prefix="iphone-drive-mnt-")
    proc = spawn("mount", mp, "--folder", src)
    lines = wait_ready(proc, 60)
    check("mounted", any(line.startswith("READY") for line in lines), " / ".join(lines))
    try:
        if ok:
            folder = os.path.join(root, "DCIM", "100APPLE")
            check("listing", sorted(os.listdir(folder)) == ["Fotoğraf ü.txt", "IMG_0001.MOV"],
                  repr(os.listdir(folder)))
            path = os.path.join(folder, "IMG_0001.MOV")
            check("size", os.path.getsize(path) == len(blob))
            with open(path, "rb") as f:
                data = b"".join(iter(lambda: f.read(65536), b""))
                check("sha256", hashlib.sha256(data).digest() == hashlib.sha256(blob).digest())
                f.seek(2_000_000)
                check("seek+read", f.read(5000) == blob[2_000_000:2_005_000])
            with open(os.path.join(folder, "Fotoğraf ü.txt"), encoding="utf-8") as f:
                check("unicode name", f.read() == "hello")
            for name, action in [
                ("write refused", lambda: open(os.path.join(folder, "new.txt"), "w").close()),
                ("modify refused", lambda: open(path, "r+b").close()),
                ("delete refused", lambda: os.remove(path)),
                ("rename refused", lambda: os.rename(path, path + ".x")),
                ("mkdir refused", lambda: os.mkdir(os.path.join(folder, "x"))),
            ]:
                try:
                    action()
                    check(name, False, "operation succeeded")
                except OSError as e:
                    check(name, True, f"({type(e).__name__})")
            check("source untouched", hashlib.sha256(open(os.path.join(src, "DCIM", "100APPLE", "IMG_0001.MOV"), "rb").read()).digest()
                  == hashlib.sha256(blob).digest())
    except Exception as e:
        check("unexpected error", False, f"{type(e).__name__}: {e}")
    finally:
        _stop(proc, mp)
    time.sleep(2)
    check("unmounted", not os.path.exists(os.path.join(root, "DCIM")))
    shutil.rmtree(src, ignore_errors=True)
    if not IS_WINDOWS:
        os.rmdir(mp)

    text = "\n".join(report) + f"\n{'OK' if ok else 'FAILED'}\n"
    if out:
        with open(out, "w", encoding="utf-8") as f:
            f.write(text)
    if sys.stdout:
        print(text, end="")
    return 0 if ok else 1


def main(argv: list[str] | None = None) -> int:
    # Windows consoles and pipes default to cp1252; the GUI reads the mount process as UTF-8.
    for stream in (sys.stdout, sys.stderr):
        if stream is not None and hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser(prog="iPhoneDrive", description="Mount an iPhone as a read-only drive.")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="cmd")
    m = sub.add_parser("mount", help="mount and stay in the foreground")
    m.add_argument("mountpoint", help="drive letter like I: (Windows) or an empty folder")
    m.add_argument("--udid", help="which iPhone, if several are connected")
    m.add_argument("--folder", help=argparse.SUPPRESS)  # test backend
    t = sub.add_parser("selftest", help="mount a test folder and verify it is read-only")
    t.add_argument("--out", help="also write the report to this file")
    args = parser.parse_args(argv)

    if args.cmd == "mount":
        from .mount import mount
        return mount(args.mountpoint, args.udid, args.folder)
    if args.cmd == "selftest":
        return selftest(args.out)
    from .gui import run
    return run()
