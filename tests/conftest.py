"""A printer that exists only in memory. It replaces bleak, not the driver."""

from __future__ import annotations

import asyncio

import pytest

from mxw01 import aio
from mxw01 import protocol as p


class FakePrinter:
    """Answers like a real MXW01, and can misbehave on request."""

    def __init__(self) -> None:
        self.paper = True
        self.temperature = 25
        self.error = 0
        self.error_code = 0
        self.silent = False
        self.wrong_checksum = False
        self.stall_every = 0
        self.drop_after: int | None = None
        self.in_range = True
        self.states: list[int] = []  # one per status request, then 0
        self.status_size = 10
        self.mute: set[int] = set()  # commands left unanswered
        self.drop_on: int | None = None
        self.broken_writes = False
        self.hang_on_row: int | None = None
        self.hang_on_connect = False
        self.fail_connects = 0
        self.connects = 0
        self.disconnects = 0
        self.commands: list[tuple[int, bytes]] = []
        self.data = bytearray()  # every image received
        self.checksum = 0  # of the current one
        self.writes = 0

    def client(self, target: object, disconnected_callback, timeout: float) -> FakeClient:
        self.target = target
        return FakeClient(self, disconnected_callback)


class FakeClient:
    def __init__(self, printer: FakePrinter, on_disconnect) -> None:
        self.printer = printer
        self.on_disconnect = on_disconnect
        self.is_connected = False

    async def connect(self) -> None:
        self.printer.connects += 1
        if self.printer.fail_connects:
            self.printer.fail_connects -= 1
            raise OSError("connection refused")
        self.is_connected = True
        if self.printer.hang_on_connect:
            self.printer.hang_on_connect = False
            await asyncio.sleep(60)

    async def disconnect(self) -> None:
        self.printer.disconnects += 1
        self.drop()

    def drop(self) -> None:
        if self.is_connected:
            self.is_connected = False
            self.on_disconnect(self)

    async def start_notify(self, _characteristic, handler) -> None:
        self.handler = handler

    async def write_gatt_char(self, characteristic, data, response) -> None:
        assert response is False
        printer = self.printer
        if printer.broken_writes:
            raise OSError("broken")
        if characteristic == p.CHAR_DATA:
            printer.writes += 1
            if printer.hang_on_row == printer.writes:
                await asyncio.sleep(60)
            if printer.stall_every and printer.writes % printer.stall_every == 0:
                raise OSError("the queue is full")
            printer.data += data
            printer.checksum = p.crc8(data, printer.checksum)
            if printer.drop_after == len(printer.data) // p.WIDTH_BYTES:
                self.drop()
            return
        command, payload = p.parse_notification(data)
        printer.commands.append((command, payload))
        if printer.drop_on == command:
            printer.drop_on = None
            self.drop()
            return
        if printer.silent or command in printer.mute:
            return
        if command == p.CMD_STATUS:
            status = bytearray(10)
            status[0] = printer.states.pop(0) if printer.states else 0
            status[3], status[4], status[6] = 0x64, printer.temperature, printer.error
            status[7], status[9] = printer.error_code, 0 if printer.paper else 7
            self.reply(command, bytes(status[: printer.status_size]))
        elif command in (p.CMD_PRINT, p.CMD_FEED):
            if command == p.CMD_PRINT:
                printer.checksum = 0
            self.reply(command, b"\x00")
        elif command == p.CMD_FLUSH:
            checksum = printer.checksum ^ printer.wrong_checksum
            self.reply(p.CMD_PRINT_DONE, bytes([0, checksum, checksum]))

    def reply(self, command: int, payload: bytes) -> None:
        # A real notification: one 0x00 after the payload, not a checksum and FF.
        header = bytes([0x22, 0x21, command, 0]) + len(payload).to_bytes(2, "little")
        self.handler(None, bytearray(header + payload + b"\x00"))


@pytest.fixture
def printer(monkeypatch: pytest.MonkeyPatch) -> FakePrinter:
    fake = FakePrinter()

    async def find(_filter, timeout):
        return "found-by-scan" if fake.in_range else None

    monkeypatch.setattr(aio, "BleakClient", fake.client)
    monkeypatch.setattr(aio.BleakScanner, "find_device_by_filter", find)
    monkeypatch.setattr(aio, "REPLY_TIMEOUT_S", 0.1)
    monkeypatch.setattr(aio, "PACE_S", 0.0)
    return fake
