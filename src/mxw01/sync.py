"""The same driver without asyncio."""

from __future__ import annotations

import asyncio
import os
import threading
from collections.abc import Coroutine, Iterable
from concurrent.futures import CancelledError, ThreadPoolExecutor
from typing import TYPE_CHECKING, Any, TypeVar

from . import aio
from .aio import DEFAULT_FEED, DEFAULT_INTENSITY, AsyncMXW01, FoundPrinter
from .errors import PrinterOffline
from .protocol import Status

if TYPE_CHECKING:
    from PIL import Image

T = TypeVar("T")


def discover(timeout: float = 5.0) -> list[FoundPrinter]:
    """List the printers in range, strongest signal first."""
    # In a thread of its own, so it also works where a loop is running, like in Jupyter.
    with ThreadPoolExecutor(1) as pool:
        return pool.submit(lambda: asyncio.run(aio.discover(timeout))).result()


class MXW01:
    """An MXW01 printer. Same methods as `AsyncMXW01`, without `await`.

    The connection has to outlive each call, so its event loop runs in a background thread
    until `close`. Use it as a context manager, or call `close` yourself.
    """

    def __init__(self, address: str | None = None, *, min_gap: float = 20.0) -> None:
        self._printer = AsyncMXW01(address, min_gap=min_gap)
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        self._guard = threading.Lock()

    def __enter__(self) -> MXW01:
        try:
            self.open()
        except BaseException:
            self.close()
            raise
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _call(self, coroutine: Coroutine[Any, Any, T]) -> T:
        with self._guard:
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._printer._lock = asyncio.Lock()  # a lock belongs to one loop
                self._thread = threading.Thread(
                    target=self._loop.run_forever, name="mxw01", daemon=True
                )
                self._thread.start()
            future = asyncio.run_coroutine_threadsafe(coroutine, self._loop)
        try:
            return future.result()
        except CancelledError:
            raise PrinterOffline("the printer was closed") from None
        except BaseException:
            # Ctrl-C lands here: stop the work in the other thread too.
            future.cancel()
            raise

    @property
    def is_open(self) -> bool:
        return self._printer.is_open

    def open(self, attempts: int = 3) -> None:
        """Find the printer and connect. Does nothing if already connected."""
        self._call(self._printer.open(attempts))

    def close(self) -> None:
        """Disconnect, after the current print if there is one.

        The printer falls asleep about ten minutes later.
        """
        # Holding the guard keeps other threads from queueing work on a loop about to stop.
        with self._guard:
            loop, thread = self._loop, self._thread
            if loop is None or thread is None:
                return
            try:
                asyncio.run_coroutine_threadsafe(self._shut_down(), loop).result()
            finally:
                self._loop = self._thread = None
                loop.call_soon_threadsafe(loop.stop)
                thread.join()
                loop.close()

    async def _shut_down(self) -> None:
        await self._printer.close()
        rest = asyncio.all_tasks() - {asyncio.current_task()}
        for task in rest:
            task.cancel()
        await asyncio.gather(*rest, return_exceptions=True)

    def status(self) -> Status:
        """Read paper, temperature, supply and error flag."""
        return self._call(self._printer.status())

    def keepalive(self) -> Status:
        """Keep the printer awake. Call it every five minutes. Uses no paper."""
        return self._call(self._printer.keepalive())

    def feed(self, units: int = DEFAULT_FEED) -> None:
        """Advance the paper. One unit is about 1.5 mm."""
        self._call(self._printer.feed(units))

    def print_image(
        self,
        image: Image.Image | str | os.PathLike[str],
        *,
        dither: bool = True,
        rotate: bool = True,
        feed: int = DEFAULT_FEED,
        intensity: int = DEFAULT_INTENSITY,
    ) -> None:
        """Print a Pillow image or an image file. See `AsyncMXW01.print_image`."""
        self._call(
            self._printer.print_image(
                image, dither=dither, rotate=rotate, feed=feed, intensity=intensity
            )
        )

    def print_lines(
        self,
        lines: Iterable[bytes],
        *,
        feed: int = DEFAULT_FEED,
        intensity: int = DEFAULT_INTENSITY,
    ) -> None:
        """Print rows of 48 bytes. See `AsyncMXW01.print_lines`."""
        self._call(self._printer.print_lines(lines, feed=feed, intensity=intensity))
