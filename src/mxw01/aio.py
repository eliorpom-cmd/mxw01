"""The driver itself, on asyncio."""

from __future__ import annotations

import asyncio
import logging
import os
import time
from collections.abc import Iterable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from bleak import BleakClient, BleakScanner
from bleak.backends.device import BLEDevice
from bleak.backends.scanner import AdvertisementData

from . import protocol as p
from .errors import PrinterError, PrinterNoPaper, PrinterOffline, PrinterTooHot, TransferError

if TYPE_CHECKING:
    from PIL import Image

log = logging.getLogger("mxw01")

DEFAULT_INTENSITY = 0x5D
# Above this the head cooks.
MAX_INTENSITY = 0xC0

# The head keeps climbing for a second or two after a print ends, so this leaves headroom
# under the 45 C it should never pass.
START_BELOW_C = 38

# One feed unit is about 1.5 mm. Seven bring the end of the print past the tear bar.
DEFAULT_FEED = 7

SCAN_TIMEOUT_S = 8.0
CONNECT_TIMEOUT_S = 15.0
# Finding the services and subscribing come on top, and bleak does not bound them on macOS.
SETUP_TIMEOUT_S = 25.0
BUSY_TIMEOUT_S = 20.0
REPLY_TIMEOUT_S = 4.0
WRITE_TIMEOUT_S = 5.0
PRINT_BASE_TIMEOUT_S = 8.0
PRINT_S_PER_LINE = 0.07

# Pacing of the image data. A write that stalls means the pace is too tight for this
# transfer (a warm head, a busy 2.4 GHz band), so it slows down and stays slowed.
PACE_S = 0.008
PACE_STEP_S = 0.003
PACE_MAX_S = 0.045
WRITE_ATTEMPTS = 8

# Print mode 0x00 ejects about 3 cm of paper after every print. This one does not.
MODE_SHORT_EJECT = 0x01


@dataclass(frozen=True)
class FoundPrinter:
    """A printer seen by `discover`."""

    address: str
    """What to pass to `MXW01(address=...)`. On macOS it is only valid on this computer."""
    name: str
    rssi: int
    """Signal strength in dBm. Closer to zero is stronger."""


def _is_printer(device: BLEDevice, advertisement: AdvertisementData) -> bool:
    name = advertisement.local_name or device.name or ""
    return p.ADVERTISED_SERVICE in advertisement.service_uuids or name.startswith("MXW01")


async def discover(timeout: float = 5.0) -> list[FoundPrinter]:
    """List the printers in range, strongest signal first."""
    try:
        seen = await BleakScanner.discover(timeout=timeout, return_adv=True)
    except Exception as err:
        raise PrinterError(f"Bluetooth scan failed: {err}") from err
    found = [
        FoundPrinter(device.address, adv.local_name or device.name or "MXW01", adv.rssi)
        for device, adv in seen.values()
        if _is_printer(device, adv)
    ]
    return sorted(found, key=lambda printer: printer.rssi, reverse=True)


class AsyncMXW01:
    """An MXW01 printer, for asyncio programs.

    Every method connects on its own if needed. Keep one instance for as long as you print:
    the open connection is what stops the printer from falling asleep.
    """

    def __init__(self, address: str | None = None, *, min_gap: float = 20.0) -> None:
        """`address` picks one printer, otherwise the first one found is used.

        `min_gap` is the least time, in seconds, between two prints. It lets the head cool.
        """
        self.address = address
        self.min_gap = min_gap
        self._client: BleakClient | None = None
        self._waiters: dict[int, asyncio.Future[bytes | None]] = {}
        self._lock = asyncio.Lock()
        self._last_print_at: float | None = None
        self._pace = PACE_S

    async def __aenter__(self) -> AsyncMXW01:
        await self.open()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    # -- connection --------------------------------------------------------------

    @property
    def is_open(self) -> bool:
        return self._client is not None and self._client.is_connected

    async def open(self, attempts: int = 3) -> None:
        """Find the printer and connect. Does nothing if already connected."""
        async with self._lock:
            await self._open(attempts)

    async def close(self) -> None:
        """Disconnect. The printer falls asleep about ten minutes later."""
        async with self._lock:
            await self._disconnect()

    async def _open(self, attempts: int = 3) -> None:
        if self.is_open:
            return
        for attempt in range(1, attempts + 1):
            try:
                await self._connect()
                return
            except PrinterOffline:
                if attempt >= attempts:
                    raise
                await asyncio.sleep(attempt)

    async def _connect(self) -> None:
        target: BLEDevice | str | None = self.address
        if target is None:
            try:
                target = await BleakScanner.find_device_by_filter(
                    _is_printer, timeout=SCAN_TIMEOUT_S
                )
            except Exception as err:
                raise PrinterError(f"Bluetooth scan failed: {err}") from err
            if target is None:
                raise PrinterOffline(
                    "no MXW01 in range: it is off, asleep or connected to another device. "
                    "Only its button wakes it."
                )
        client = BleakClient(
            target, disconnected_callback=self._on_disconnect, timeout=CONNECT_TIMEOUT_S
        )

        async def set_up() -> None:
            await client.connect()
            await client.start_notify(p.CHAR_NOTIFY, self._on_notify)

        try:
            await asyncio.wait_for(set_up(), SETUP_TIMEOUT_S)
        except BaseException as err:
            await self._quietly_disconnect(client)
            if isinstance(err, Exception):
                raise PrinterOffline(f"could not connect: {err or type(err).__name__}") from err
            raise
        self._client = client

    async def _disconnect(self) -> None:
        client, self._client = self._client, None
        if client is not None:
            await self._quietly_disconnect(client)

    @staticmethod
    async def _quietly_disconnect(client: BleakClient) -> None:
        try:
            await asyncio.wait_for(client.disconnect(), 10)
        except Exception as err:
            log.debug("disconnect failed: %s", err)

    # -- the wire ----------------------------------------------------------------

    def _on_disconnect(self, client: BleakClient) -> None:
        if client is not self._client:
            return
        self._client = None
        # Whoever waits for a reply will not get one: let them know now.
        for waiter in self._waiters.values():
            if not waiter.done():
                waiter.set_result(None)

    def _on_notify(self, _characteristic: Any, data: bytearray) -> None:
        reply = p.parse_notification(bytes(data))
        if reply is None:
            return
        command, payload = reply
        waiter = self._waiters.pop(command, None)
        if waiter is not None and not waiter.done():
            waiter.set_result(payload)

    async def _write(self, characteristic: str, data: bytes) -> None:
        if self._client is None or not self._client.is_connected:
            raise PrinterOffline("the connection was lost")
        await asyncio.wait_for(
            self._client.write_gatt_char(characteristic, data, response=False), WRITE_TIMEOUT_S
        )

    async def _send(self, command: int, payload: bytes) -> None:
        try:
            await self._write(p.CHAR_CONTROL, p.build_frame(command, payload))
        except PrinterError:
            raise
        except Exception as err:
            # The link may still claim to be up. The next call starts a fresh one.
            await self._disconnect()
            raise PrinterOffline(f"could not write: {err or type(err).__name__}") from err

    async def _ask(
        self,
        command: int,
        payload: bytes,
        *,
        reply: int | None = None,
        timeout: float | None = None,
    ) -> bytes | None:
        """Send a command and return the payload of its reply, or None if none comes."""
        expected = command if reply is None else reply
        # Listen BEFORE sending, or a fast reply finds nobody there and is lost.
        waiter: asyncio.Future[bytes | None] = asyncio.get_running_loop().create_future()
        self._waiters[expected] = waiter
        try:
            await self._send(command, payload)
            answer = await asyncio.wait_for(waiter, REPLY_TIMEOUT_S if timeout is None else timeout)
            if answer is None:
                raise PrinterOffline("the connection was lost")
            return answer
        except asyncio.TimeoutError:
            return None
        finally:
            self._waiters.pop(expected, None)

    # -- state -------------------------------------------------------------------

    async def status(self) -> p.Status:
        """Read paper, temperature, supply and error flag."""
        async with self._lock:
            await self._open()
            return await self._status()

    async def _status(self) -> p.Status:
        payload = await self._ask(p.CMD_STATUS, b"\x00")
        status = p.Status.parse(payload) if payload is not None else None
        if status is None:
            # A link that no longer answers is no use. The next call starts a fresh one.
            await self._disconnect()
            raise PrinterOffline("the printer did not answer a status request")
        return status

    async def keepalive(self) -> p.Status:
        """Keep the printer awake. Call it every five minutes. Uses no paper."""
        return await self.status()

    async def feed(self, units: int = DEFAULT_FEED) -> None:
        """Advance the paper. One unit is about 1.5 mm."""
        _check_feed(units)
        async with self._lock:
            await self._open()
            await self._feed(units)

    async def _feed(self, units: int) -> None:
        if units and await self._ask(p.CMD_FEED, units.to_bytes(2, "little")) is None:
            await self._disconnect()
            raise PrinterOffline("the printer did not answer the feed request")

    # -- printing ----------------------------------------------------------------

    async def print_image(
        self,
        image: Image.Image | str | os.PathLike[str],
        *,
        dither: bool = True,
        rotate: bool = True,
        feed: int = DEFAULT_FEED,
        intensity: int = DEFAULT_INTENSITY,
    ) -> None:
        """Print a Pillow image or an image file. Needs the `image` extra.

        See `prepare_image` for how it is scaled. `rotate=False` prints the top first.
        """
        from .image import image_to_lines

        lines = await asyncio.to_thread(image_to_lines, image, dither=dither, rotate=rotate)
        await self.print_lines(lines, feed=feed, intensity=intensity)

    async def print_lines(
        self,
        lines: Iterable[bytes],
        *,
        feed: int = DEFAULT_FEED,
        intensity: int = DEFAULT_INTENSITY,
    ) -> None:
        """Print rows of 48 bytes, first row out first, leftmost pixel in the low bit.

        Returns once the printer has confirmed the checksum of the whole image. Any other
        outcome raises, and `lines_sent` on the exception says how far it got.
        """
        rows = [bytes(line) for line in lines]
        if not 0 < len(rows) <= p.MAX_LINES:
            raise ValueError(f"a print is 1 to {p.MAX_LINES} lines, got {len(rows)}")
        for number, row in enumerate(rows):
            if len(row) != p.WIDTH_BYTES:
                raise ValueError(f"line {number} is {len(row)} bytes, expected {p.WIDTH_BYTES}")
        if not 0 <= intensity <= MAX_INTENSITY:
            raise ValueError(f"intensity must be 0 to {MAX_INTENSITY}, got {intensity}")
        _check_feed(feed)

        async with self._lock:
            await self._wait_for_gap()
            await self._open()
            await self._check_ready(intensity)
            try:
                await self._request_print(len(rows))
                try:
                    await self._transfer(rows)
                finally:
                    self._last_print_at = time.monotonic()
            except BaseException:
                # The printer may still be waiting for the rest of this job. On the same
                # connection it could take the next one for it.
                await self._disconnect()
                raise
            try:
                await self._feed(feed)
            except PrinterError as err:
                # The print is confirmed. Raising here would invite a second copy.
                log.warning("printed, but the paper feed failed: %s", err)

    async def _wait_for_gap(self) -> None:
        if self._last_print_at is not None:
            await asyncio.sleep(max(0.0, self._last_print_at + self.min_gap - time.monotonic()))

    async def _check_ready(self, intensity: int) -> None:
        """Everything that can refuse the job, before the printer hears about it."""
        await self._send(p.CMD_INTENSITY, bytes([intensity]))
        await asyncio.sleep(0.1)
        status = await self._status()
        deadline = time.monotonic() + BUSY_TIMEOUT_S
        while status.state and not status.error:  # still printing, feeding or ejecting
            if time.monotonic() > deadline:
                raise PrinterError(f"the printer stays busy (state {status.state})")
            await asyncio.sleep(0.2)
            status = await self._status()
        # Paper BEFORE the error flag: some firmwares raise both on an empty roll, and
        # the flag alone would hide the real reason.
        if status.paper is False:
            raise PrinterNoPaper("the roll is empty")
        overheated = status.error and status.error_code == p.TOO_HOT_CODE
        if overheated or status.temperature > START_BELOW_C:
            raise PrinterTooHot(
                f"head at {status.temperature} C, will not start above {START_BELOW_C} C"
            )
        if status.error:
            raise PrinterError(
                f"the printer reports error 0x{status.error_code:02X} (status {status.raw.hex()})"
            )
        if status.paper is None:
            raise PrinterError(f"cannot tell if there is paper (status {status.raw.hex()})")

    async def _request_print(self, line_count: int) -> None:
        request = line_count.to_bytes(2, "little") + bytes([0x30, MODE_SHORT_EJECT])
        reply = await self._ask(p.CMD_PRINT, request)
        if reply is None:
            raise PrinterError("no answer to the print request")
        if reply[:1] != b"\x00":
            raise PrinterError(f"print request refused: {reply.hex()}")

    async def _transfer(self, rows: list[bytes]) -> None:
        sent = 0
        try:
            pace = self._pace
            checksum = 0
            for row in rows:
                pace = await self._write_row(row, sent + 1, pace)
                checksum = p.crc8(row, checksum)
                sent += 1
                await asyncio.sleep(pace)

            done = await self._ask(
                p.CMD_FLUSH,
                b"\x00",
                reply=p.CMD_PRINT_DONE,
                timeout=PRINT_BASE_TIMEOUT_S + len(rows) * PRINT_S_PER_LINE,
            )
            if done is None:
                self._slow_down()
                raise TransferError("the printer never confirmed the end of the print")
            # Image data is never acknowledged. This checksum is the only proof that all of
            # it arrived, in order.
            if len(done) < 2 or done[1] != checksum:
                self._slow_down()
                raise TransferError(
                    f"checksum mismatch: sent 0x{checksum:02X}, printer answered {done.hex()}"
                )
        except PrinterError as err:
            error = err if isinstance(err, TransferError) else TransferError(str(err))
            error.lines_sent = max(sent, error.lines_sent)
            if error is err:
                raise
            raise error from err

    def _slow_down(self) -> None:
        """Start the next print slower: on macOS, rows sent too fast are lost in silence."""
        self._pace = min(self._pace * 2, PACE_MAX_S)

    async def _write_row(self, row: bytes, number: int, pace: float) -> float:
        """Write one row, slowing down on each stall. Returns the pace to carry on with."""
        for attempt in range(1, WRITE_ATTEMPTS + 1):
            try:
                await self._write(p.CHAR_DATA, row)
                return pace
            except asyncio.TimeoutError as err:
                # Unlike a refused write, this row may have gone out: do not repeat it.
                error = TransferError("the connection stalled")
                error.lines_sent = number
                raise error from err
            except PrinterError:
                raise
            except Exception as err:
                if attempt == WRITE_ATTEMPTS:
                    raise TransferError(f"could not send the image: {err}") from err
                pace = min(pace + PACE_STEP_S, PACE_MAX_S)
                await asyncio.sleep(pace * (attempt + 1))
        raise AssertionError("unreachable")


def _check_feed(units: int) -> None:
    if not 0 <= units <= 0xFFFF:
        raise ValueError(f"feed must be 0 to {0xFFFF}, got {units}")
