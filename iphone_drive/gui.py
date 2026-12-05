"""The window: shows what is missing, which iPhone is plugged in, and mounts it."""

import os
import queue
import subprocess
import threading
import time
import tkinter as tk
from tkinter import font as tkfont

from . import APP_NAME, __version__, prereqs
from .bridge import LoopThread
from .cli import spawn

BG, FG, MUTED = "#000000", "#ffffff", "#7a7a7a"
FONT = "Consolas" if prereqs.IS_WINDOWS else "monospace"
POLL_SECONDS = 2.0


class PixelButton(tk.Canvas):
    """A flat white 8-bit button with notched corners; inverts on hover."""

    def __init__(self, master, text: str, command, width: int = 120):
        super().__init__(master, width=width, height=34, bg=BG, highlightthickness=0, cursor="hand2")
        self.command = command
        self.enabled = True
        self.hover = False
        self.text = text
        self.font = tkfont.Font(family=FONT, size=11, weight="bold")
        self.bind("<Enter>", lambda e: self._set_hover(True))
        self.bind("<Leave>", lambda e: self._set_hover(False))
        self.bind("<ButtonRelease-1>", self._click)
        self._draw()

    def _draw(self) -> None:
        self.delete("all")
        w, h, n = int(self["width"]), int(self["height"]), 4
        fill, ink = (FG, BG) if self.enabled and not self.hover else (BG, FG)
        if not self.enabled:
            fill, ink = BG, MUTED
        notched = [n, 0, w - n, 0, w - n, n, w, n, w, h - n, w - n, h - n, w - n, h,
                   n, h, n, h - n, 0, h - n, 0, n, n, n]
        self.create_polygon(notched, fill=fill, outline=ink if fill == BG else fill)
        self.create_text(w // 2, h // 2, text=self.text, fill=ink, font=self.font)

    def _set_hover(self, value: bool) -> None:
        self.hover = value
        self._draw()

    def _click(self, _event) -> None:
        if self.enabled and self.command:
            self.command()

    def configure_button(self, text: str | None = None, enabled: bool | None = None) -> None:
        if text is not None:
            self.text = text
        if enabled is not None:
            self.enabled = enabled
            self.configure(cursor="hand2" if enabled else "arrow")
        self._draw()


class App:
    def __init__(self, root: tk.Tk):
        self.root = root
        self.events: queue.Queue = queue.Queue()
        self.proc: subprocess.Popen | None = None
        self.mounted_at: str | None = None
        self.devices: list | None = []
        self.have = (not prereqs.IS_WINDOWS, not prereqs.IS_WINDOWS)  # (apple driver, winfsp)
        self.names: dict[str, str] = {}
        self.busy = False

        root.title(APP_NAME)
        root.configure(bg=BG, padx=28, pady=24)
        root.resizable(False, False)
        big = tkfont.Font(family=FONT, size=16, weight="bold")
        body = tkfont.Font(family=FONT, size=10)
        self.body = body

        tk.Label(root, text="iPHONE DRIVE", font=big, bg=BG, fg=FG).pack(anchor="w")
        tk.Label(root, text=f"v{__version__}  photos & videos as a drive letter", font=body,
                 bg=BG, fg=MUTED).pack(anchor="w", pady=(0, 16))

        self.req_frame = tk.Frame(root, bg=BG)
        self.req_frame.pack(fill="x")
        self.apple_row = self._req_row("Apple device driver", "GET", prereqs.open_apple_devices_store)
        self.winfsp_row = self._req_row("WinFsp drive support", "INSTALL", self._install_winfsp)

        self.device_label = tk.Label(root, text="", font=tkfont.Font(family=FONT, size=12, weight="bold"),
                                     bg=BG, fg=FG, anchor="w")
        self.device_label.pack(fill="x", pady=(18, 0))
        self.status = tk.Label(root, text="", font=body, bg=BG, fg=MUTED, anchor="w", justify="left",
                               wraplength=420)
        self.status.pack(fill="x", pady=(2, 16))

        row = tk.Frame(root, bg=BG)
        row.pack(fill="x")
        self.letter = tk.StringVar()
        self.letter_menu = tk.OptionMenu(row, self.letter, "")
        self.letter_menu.configure(font=body, bg=BG, fg=FG, activebackground=FG, activeforeground=BG,
                                   highlightthickness=1, highlightbackground=FG, relief="flat", width=4)
        self.letter_menu["menu"].configure(font=body, bg=BG, fg=FG, activebackground=FG, activeforeground=BG)
        if prereqs.IS_WINDOWS:
            tk.Label(row, text="DRIVE", font=body, bg=BG, fg=MUTED).pack(side="left", padx=(0, 8))
            self.letter_menu.pack(side="left", padx=(0, 16))
        self.mount_btn = PixelButton(row, "MOUNT", self._toggle_mount)
        self.mount_btn.pack(side="left", padx=(0, 10))
        self.open_btn = PixelButton(row, "OPEN", self._open)
        self.open_btn.pack(side="left")

        tk.Label(root, text="Read-only: nothing on the iPhone can be changed or deleted.",
                 font=body, bg=BG, fg=MUTED, anchor="w").pack(fill="x", pady=(18, 0))

        root.protocol("WM_DELETE_WINDOW", self._quit)
        self._refresh_letters()
        threading.Thread(target=self._watch_devices, daemon=True).start()
        self._tick()

    # ---- requirements -------------------------------------------------
    def _req_row(self, label: str, action: str, command) -> dict:
        frame = tk.Frame(self.req_frame, bg=BG)
        mark = tk.Label(frame, text="[ ]", font=self.body, bg=BG, fg=FG, width=4, anchor="w")
        mark.pack(side="left")
        tk.Label(frame, text=label, font=self.body, bg=BG, fg=FG, width=24, anchor="w").pack(side="left")
        btn = PixelButton(frame, action, command, width=96)
        return {"frame": frame, "mark": mark, "btn": btn}

    def _show_req(self, row: dict, ok: bool) -> None:
        row["frame"].pack(fill="x", pady=2)
        row["mark"].configure(text="[x]" if ok else "[ ]", fg=FG if ok else MUTED)
        if ok:
            row["btn"].pack_forget()
        else:
            row["btn"].pack(side="right")

    def _install_winfsp(self) -> None:
        if self.busy:
            return
        self.busy = True
        self._set_status("Downloading WinFsp - Windows will ask for permission...")

        def work():
            try:
                prereqs.install_winfsp()
                self.events.put(("status", "WinFsp installed."))
            except Exception as e:
                self.events.put(("status", f"WinFsp install failed: {e}"))
            self.events.put(("idle", None))

        threading.Thread(target=work, daemon=True).start()

    # ---- device polling -----------------------------------------------
    def _watch_devices(self) -> None:
        from pymobiledevice3.lockdown import create_using_usbmux
        from pymobiledevice3.usbmux import list_devices

        loop = LoopThread("poll")
        while True:
            if prereqs.IS_WINDOWS:
                self.events.put(("prereqs", (prereqs.apple_driver_running(), prereqs.winfsp_installed())))
            if self.proc is None:
                try:
                    found = [d for d in loop.run(list_devices(), 5) if d.is_usb]
                    for d in found:
                        if d.serial not in self.names:
                            self.names[d.serial] = self._device_name(loop, create_using_usbmux, d.serial)
                except Exception:
                    found = None  # usbmuxd not reachable
                self.events.put(("devices", found))
            time.sleep(POLL_SECONDS)

    @staticmethod
    def _device_name(loop, create_using_usbmux, serial: str) -> str:
        try:
            lockdown = loop.run(create_using_usbmux(serial=serial, autopair=False), 10)
            info = lockdown.short_info
            loop.run(lockdown.close(), 5)
            return f"{info.get('DeviceName') or 'iPhone'}  ·  iOS {info.get('ProductVersion') or '?'}"
        except Exception:
            return "iPhone (not trusted yet)"

    # ---- mounting -----------------------------------------------------
    def _mountpoint(self) -> str:
        if prereqs.IS_WINDOWS:
            return self.letter.get()
        path = os.path.join(prereqs.log_dir(), "mnt")
        os.makedirs(path, exist_ok=True)
        return path

    def _toggle_mount(self) -> None:
        if self.proc:
            self._unmount()
            return
        udid = self.devices[0].serial if self.devices else None
        mp = self._mountpoint()
        args = ["mount", mp] + (["--udid", udid] if udid else [])
        self.proc = spawn(*args)
        self.mount_btn.configure_button("CANCEL")
        self._set_status("Starting...")
        proc = self.proc

        def read():
            for line in proc.stdout:
                kind, _, text = line.rstrip().partition(" ")
                self.events.put(("child", (kind, text)))
            self.events.put(("exited", proc))

        threading.Thread(target=read, daemon=True).start()

    def _unmount(self) -> None:
        proc, mp = self.proc, self._mountpoint()
        if not proc:
            return
        if not prereqs.IS_WINDOWS:
            prereqs.unmount_linux(mp)
        proc.terminate()
        self._set_status("Unmounted. Safe to unplug.")

    def _open(self) -> None:
        if not self.mounted_at:
            return
        target = self.mounted_at + "\\" if prereqs.IS_WINDOWS else self.mounted_at
        dcim = os.path.join(target, "DCIM")
        target = dcim if os.path.isdir(dcim) else target
        if prereqs.IS_WINDOWS:
            os.startfile(target)
        else:
            subprocess.Popen(["xdg-open", target])

    # ---- event loop ---------------------------------------------------
    def _tick(self) -> None:
        while True:
            try:
                kind, value = self.events.get_nowait()
            except queue.Empty:
                break
            self._handle(kind, value)
        self._render()
        self.root.after(150, self._tick)

    def _handle(self, kind: str, value) -> None:
        if kind == "devices":
            self.devices = value
        elif kind == "prereqs":
            self.have = value
        elif kind == "status":
            self._set_status(value)
        elif kind == "idle":
            self.busy = False
        elif kind == "child":
            ckind, text = value
            if ckind == "STATUS":
                self._set_status(text)
            elif ckind == "DEVICE":
                name, _model, ios = (text.split("|") + ["", ""])[:3]
                self.device_label.configure(text=f"{name}  ·  iOS {ios}")
            elif ckind == "READY":
                self.mounted_at = text
                self._set_status(f"Mounted at {text}. Copy photos from DCIM. UNMOUNT before unplugging.")
                self._open()
            elif ckind == "ERROR":
                self._set_status(text)
        elif kind == "exited" and value is self.proc:
            self.proc = None
            self.mounted_at = None
            self._refresh_letters()

    def _render(self) -> None:
        apple, winfsp = self.have
        if prereqs.IS_WINDOWS:
            self._show_req(self.apple_row, apple)
            self._show_req(self.winfsp_row, winfsp)
        if self.proc is None:
            if self.devices is None:
                self.device_label.configure(text="Waiting for Apple device driver")
            elif not self.devices:
                self.device_label.configure(text="Plug in your iPhone and unlock it")
            else:
                self.device_label.configure(text=self.names.get(self.devices[0].serial, "iPhone"))
            ready = apple and winfsp and bool(self.devices) and bool(self._mountpoint())
            self.mount_btn.configure_button("MOUNT", ready)
        else:
            self.mount_btn.configure_button("UNMOUNT" if self.mounted_at else "CANCEL", True)
        self.open_btn.configure_button(enabled=bool(self.mounted_at))
        self.letter_menu.configure(state="disabled" if self.proc else "normal")

    def _refresh_letters(self) -> None:
        letters = prereqs.free_drive_letters()
        menu = self.letter_menu["menu"]
        menu.delete(0, "end")
        for letter in letters:
            menu.add_command(label=letter, command=lambda v=letter: self.letter.set(v))
        if self.letter.get() not in letters:
            self.letter.set("I:" if "I:" in letters else (letters[0] if letters else ""))

    def _set_status(self, text: str) -> None:
        self.status.configure(text=text)

    def _quit(self) -> None:
        self._unmount()
        self.root.destroy()


def run() -> int:
    root = tk.Tk()
    App(root)
    root.mainloop()
    return 0
