"""Driver for the MXW01 Bluetooth thermal printer."""

from .aio import AsyncMXW01, FoundPrinter
from .aio import discover as discover_async
from .errors import (
    PrinterError,
    PrinterNoPaper,
    PrinterOffline,
    PrinterTooHot,
    TransferError,
)
from .image import image_to_lines, prepare_image
from .protocol import WIDTH_BYTES, WIDTH_PIXELS, Status
from .sync import MXW01, discover

__all__ = [
    "MXW01",
    "WIDTH_BYTES",
    "WIDTH_PIXELS",
    "AsyncMXW01",
    "FoundPrinter",
    "PrinterError",
    "PrinterNoPaper",
    "PrinterOffline",
    "PrinterTooHot",
    "Status",
    "TransferError",
    "discover",
    "discover_async",
    "image_to_lines",
    "prepare_image",
]
