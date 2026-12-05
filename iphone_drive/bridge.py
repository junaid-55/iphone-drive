"""Run pymobiledevice3's async API from synchronous code (FUSE callbacks, the GUI)."""

import asyncio
import threading


class LoopThread:
    """One asyncio event loop running forever on a daemon thread."""

    def __init__(self, name: str = "asyncio"):
        self.loop = asyncio.new_event_loop()
        self._thread = threading.Thread(target=self.loop.run_forever, name=name, daemon=True)
        self._thread.start()

    def run(self, coro, timeout: float | None = None):
        """Run a coroutine on the loop and block until it finishes."""
        return asyncio.run_coroutine_threadsafe(coro, self.loop).result(timeout)

    def stop(self) -> None:
        self.loop.call_soon_threadsafe(self.loop.stop)
