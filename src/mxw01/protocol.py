"""The MXW01 wire format: UUIDs, frames, checksum and status layout.

Nothing here touches Bluetooth. docs/protocol.md says how each fact was measured.
"""

from __future__ import annotations

from dataclasses import dataclass

# The printer ADVERTISES af30 and EXPOSES ae30: a scan filtering on ae30 finds nothing.
ADVERTISED_SERVICE = "0000af30-0000-1000-8000-00805f9b34fb"
CHAR_CONTROL = "0000ae01-0000-1000-8000-00805f9b34fb"
CHAR_NOTIFY = "0000ae02-0000-1000-8000-00805f9b34fb"
CHAR_DATA = "0000ae03-0000-1000-8000-00805f9b34fb"

CMD_STATUS = 0xA1
CMD_INTENSITY = 0xA2
CMD_FEED = 0xA3
CMD_PRINT = 0xA9
CMD_PRINT_DONE = 0xAA
CMD_FLUSH = 0xAD

WIDTH_PIXELS = 384
WIDTH_BYTES = WIDTH_PIXELS // 8
MAX_LINES = 0xFFFF

# What `Status.error_code` means when the error flag is set. Read by CatPrinterBLE (MIT).
NO_PAPER_CODES = (0x01, 0x09)
TOO_HOT_CODE = 0x04


def _crc8_table() -> bytes:
    table = bytearray()
    for byte in range(256):
        for _ in range(8):
            byte = ((byte << 1) ^ 0x07) & 0xFF if byte & 0x80 else byte << 1
        table.append(byte)
    return bytes(table)


_CRC8 = _crc8_table()


def crc8(data: bytes, crc: int = 0) -> int:
    """CRC-8 (polynomial 0x07, init 0). Pass the previous result to accumulate."""
    for byte in data:
        crc = _CRC8[crc ^ byte]
    return crc


def build_frame(command: int, payload: bytes) -> bytes:
    """22 21 | command | 00 | length (LE, 2 bytes) | payload | crc8(payload) | FF"""
    header = bytes([0x22, 0x21, command, 0x00]) + len(payload).to_bytes(2, "little")
    return header + payload + bytes([crc8(payload), 0xFF])


def parse_notification(data: bytes) -> tuple[int, bytes] | None:
    """Return (command, payload), or None if this is not a complete notification.

    Replies end with ONE byte after the payload, always 0x00. It is not a checksum,
    and there is no second one to wait for.
    """
    if len(data) < 7 or data[0] != 0x22 or data[1] != 0x21:
        return None
    end = 6 + int.from_bytes(data[4:6], "little")
    if len(data) < end:
        return None
    return data[2], bytes(data[6:end])


@dataclass(frozen=True)
class Status:
    """What the printer says about itself."""

    state: int
    """0 idle, 1 printing, 2 feeding, 3 ejecting."""
    paper: bool | None
    """False when the roll is empty. None if the reply was too short to say."""
    temperature: int
    """Print head temperature, in degrees Celsius."""
    supply: int
    """Reads like a charge level at rest and sags while printing. Not a battery percentage."""
    error: int
    """Error flag, 0 when all is well. It can stay 0 when the paper is out: read `paper`."""
    error_code: int
    """Detail of the error, only meaningful when `error` is not 0."""
    raw: bytes
    """The whole status payload."""

    @classmethod
    def parse(cls, payload: bytes) -> Status | None:
        if len(payload) < 8:
            return None
        paper = payload[9] == 0 if len(payload) > 9 else None
        if payload[6] and payload[7] in NO_PAPER_CODES:
            paper = False
        return cls(
            state=payload[0],
            paper=paper,
            temperature=payload[4],
            supply=payload[3],
            error=payload[6],
            error_code=payload[7],
            raw=payload,
        )
