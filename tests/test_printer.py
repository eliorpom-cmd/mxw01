import asyncio
import time

import pytest

import mxw01
from mxw01 import MXW01, AsyncMXW01, aio
from mxw01 import protocol as p


def rows(count: int) -> list[bytes]:
    # Each row carries its number, so a lost or swapped row changes the checksum.
    return [bytes([n + 1]) + bytes(p.WIDTH_BYTES - 1) for n in range(count)]


def sent(printer) -> list[int]:
    return [command for command, _ in printer.commands]


def test_print_order_on_the_wire(printer):
    with MXW01() as mx:
        mx.print_lines(iter(rows(20)), feed=7)
    assert bytes(printer.data) == b"".join(rows(20))
    assert printer.commands == [
        (p.CMD_INTENSITY, b"\x5d"),
        (p.CMD_STATUS, b"\x00"),
        (p.CMD_PRINT, bytes([20, 0, 0x30, 0x01])),
        (p.CMD_FLUSH, b"\x00"),
        (p.CMD_FEED, b"\x07\x00"),
    ]


@pytest.mark.parametrize(
    ("setup", "error"),
    [
        ({"paper": False}, mxw01.PrinterNoPaper),
        # Some firmwares also raise the error flag on an empty roll.
        ({"paper": False, "error": 1}, mxw01.PrinterNoPaper),
        ({"error": 1, "error_code": 9}, mxw01.PrinterNoPaper),
        ({"temperature": 39}, mxw01.PrinterTooHot),
        ({"error": 1, "error_code": 4}, mxw01.PrinterTooHot),
        ({"error": 1, "error_code": 8}, mxw01.PrinterError),
        ({"silent": True}, mxw01.PrinterOffline),
    ],
)
def test_refusals_send_no_image_data(printer, setup, error):
    vars(printer).update(setup)
    with MXW01() as mx, pytest.raises(error) as caught:
        mx.print_lines(rows(5))
    assert type(caught.value) is error
    assert caught.value.lines_sent == 0
    assert not printer.data and p.CMD_PRINT not in sent(printer)


@pytest.mark.parametrize(
    ("lines", "options"),
    [
        ([], {}),
        ([bytes(64)], {}),
        (rows(1), {"intensity": 0xC1}),
        (rows(1), {"feed": -1}),
    ],
)
def test_bad_arguments_never_reach_the_radio(printer, lines, options):
    mx = MXW01()
    with pytest.raises(ValueError):
        mx.print_lines(lines, **options)
    mx.close()
    assert printer.connects == 0


def test_wrong_checksum_is_an_error(printer):
    printer.wrong_checksum = True
    with MXW01() as mx, pytest.raises(mxw01.TransferError, match="checksum") as caught:
        mx.print_lines(rows(12))
    assert caught.value.lines_sent == 12
    assert p.CMD_FEED not in sent(printer)


def test_stalled_writes_are_repeated_once_each(printer):
    printer.stall_every = 7
    with MXW01() as mx:
        mx.print_lines(rows(30))
    assert bytes(printer.data) == b"".join(rows(30))


def test_connection_lost_half_way(printer):
    printer.drop_after = 4
    with MXW01() as mx:
        with pytest.raises(mxw01.TransferError) as caught:
            mx.print_lines(rows(10))
        assert caught.value.lines_sent == 4
        assert not mx.is_open
        assert mx.status().paper  # reconnects on its own
    assert printer.connects == 2


def test_a_failed_feed_does_not_fail_a_confirmed_print(printer, monkeypatch):
    async def broken(self, units):
        raise mxw01.PrinterOffline("gone")

    monkeypatch.setattr(AsyncMXW01, "_feed", broken)
    with MXW01() as mx:
        mx.print_lines(rows(3))


def test_nothing_in_range(printer):
    printer.in_range = False
    mx = MXW01()
    with pytest.raises(mxw01.PrinterOffline, match="button"):
        mx.open(attempts=1)
    mx.close()


def test_connection_is_retried(printer):
    printer.fail_connects = 1
    with MXW01(address="AA:BB") as mx:
        assert mx.is_open
    assert printer.target == "AA:BB"
    assert printer.connects == 2


def test_silent_printer_gets_a_fresh_connection(printer):
    with MXW01() as mx:
        printer.silent = True
        with pytest.raises(mxw01.PrinterOffline):
            mx.status()
        printer.silent = False
        assert mx.status().temperature == 25
    assert printer.connects == 2


def test_gap_between_two_prints(printer):
    with MXW01(min_gap=0.5) as mx:
        mx.print_lines(rows(1))
        start = time.monotonic()
        mx.print_lines(rows(1))
    assert time.monotonic() - start >= 0.45


def test_concurrent_calls_do_not_mix(printer):
    async def scenario():
        async with AsyncMXW01(min_gap=0) as mx:
            await asyncio.gather(*(mx.print_lines(rows(5), feed=0) for _ in range(3)), mx.status())

    asyncio.run(scenario())
    assert bytes(printer.data) == b"".join(rows(5)) * 3


def test_close_is_repeatable_and_reopens(printer):
    mx = MXW01()
    mx.close()
    mx.feed(3)
    mx.close()
    mx.close()
    assert mx.status().paper
    mx.close()
    assert printer.connects == printer.disconnects == 2


def test_discover_keeps_only_printers(monkeypatch):
    class Device:
        def __init__(self, address, name):
            self.address, self.name = address, name

    class Advert:
        def __init__(self, name, uuids, rssi):
            self.local_name, self.service_uuids, self.rssi = name, uuids, rssi

    async def scan(timeout, return_adv):
        return {
            "1": (Device("1", None), Advert(None, [p.ADVERTISED_SERVICE], -80)),
            "2": (Device("2", "Headphones"), Advert("Headphones", [], -40)),
            "3": (Device("3", "MXW01"), Advert("MXW01", [], -50)),
        }

    monkeypatch.setattr(aio.BleakScanner, "discover", scan)
    assert [found.address for found in mxw01.discover()] == ["3", "1"]
