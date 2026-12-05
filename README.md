# iPhone Drive

Mounts an iPhone's photos and videos as a **read-only drive letter** on Windows
(for example `I:\DCIM`), so you can browse and copy them in File Explorer like a
USB stick. Nothing on the phone can be changed or deleted through the drive.

It talks to the phone over Apple File Conduit (AFC), the same service iTunes and
Linux's `ifuse` use, and serves it to Windows through [WinFsp](https://winfsp.dev).

## Using it (Windows)

1. Download `iPhoneDrive.exe` from the latest release (or the latest `build` run's artifacts).
2. Run it. The window shows two requirements; click the button next to any that is missing:
   - **Apple device driver**: opens the *Apple Devices* app in the Microsoft Store
     (iTunes also works). Install it once.
   - **WinFsp drive support**: downloads the official WinFsp installer and runs it
     (Windows asks for admin permission once).
3. Plug in the iPhone and unlock it. The first time, the phone asks
   *Trust This Computer?* Tap **Trust** and enter the passcode.
4. Pick a drive letter and click **MOUNT**. Explorer opens on `DCIM`.
5. Click **UNMOUNT** (or close the window) before unplugging.

The drive disappears by itself if the phone is unplugged.
Logs: `%LOCALAPPDATA%\iPhoneDrive\mount.log`.

Windows SmartScreen may warn about the unsigned `.exe`: *More info → Run anyway*.

## Command line

```
iPhoneDrive.exe                    open the window
iPhoneDrive.exe mount I:           mount without the window (Ctrl+C to stop)
iPhoneDrive.exe selftest           mount a generated test folder and check it is read-only
```

## Development

Works on Linux too (libfuse2 + usbmuxd), which is how it is tested against a real phone:

```
uv venv .venv && uv pip install -r requirements.txt
.venv/bin/python -m iphone_drive selftest
.venv/bin/python -m iphone_drive mount ~/iphone-mnt
```

CI builds and self-tests the `.exe` on every push to `main`; pushing a `v*` tag
publishes it as a release.

| File | What it does |
| --- | --- |
| `iphone_drive/backend.py` | Talks to the phone (AFC) or a local folder (tests) |
| `iphone_drive/fs.py` | Read-only FUSE filesystem with caching and read-ahead |
| `iphone_drive/mount.py` | Mount process: connects, mounts, unmounts if the phone goes away |
| `iphone_drive/prereqs.py` | Windows checks and installers (Apple driver, WinFsp, drive letters) |
| `iphone_drive/gui.py` | The window |
| `iphone_drive/cli.py` | Command line and self-test |
