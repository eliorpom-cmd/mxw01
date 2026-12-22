import asyncio
import threading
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
        ({"status_size": 9}, mxw01.PrinterError),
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


def test_failed_job_leaves_no_half_open_session(printer):
    printer.wrong_checksum = True
    with MXW01(min_gap=0) as mx:
        with pytest.raises(mxw01.TransferError):
            mx.print_lines(rows(3))
        assert not mx.is_open
        printer.wrong_checksum = False
        mx.print_lines(rows(3))
    assert printer.connects == 2


def test_cancelled_print_drops_the_connection(printer):
    printer.hang_on_row = 2

    async def scenario():
        async with AsyncMXW01() as mx:
            job = asyncio.create_task(mx.print_lines(rows(5)))
            while printer.writes < 2:  # noqa: ASYNC110
                await asyncio.sleep(0.01)
            job.cancel()
            with pytest.raises(asyncio.CancelledError):
                await job
            assert not mx.is_open

    asyncio.run(scenario())


def test_unanswered_print_request(printer):
    printer.mute = {p.CMD_PRINT}
    with MXW01() as mx:
        with pytest.raises(mxw01.PrinterError) as caught:
            mx.print_lines(rows(3))
        assert caught.value.lines_sent == 0 and not mx.is_open


def test_broken_link_is_replaced(printer):
    with MXW01() as mx:
        printer.broken_writes = True
        with pytest.raises(mxw01.PrinterOffline):
            mx.status()
        printer.broken_writes = False
        assert mx.status().paper
    assert printer.connects == 2


def test_connection_that_hangs_is_retried(printer, monkeypatch):
    monkeypatch.setattr(aio, "SETUP_TIMEOUT_S", 0.1)
    printer.hang_on_connect = True
    with MXW01() as mx:
        assert mx.is_open
    assert printer.connects == 2


def test_stalled_row_counts_as_sent(printer, monkeypatch):
    monkeypatch.setattr(aio, "WRITE_TIMEOUT_S", 0.1)
    printer.hang_on_row = 1
    with MXW01() as mx, pytest.raises(mxw01.TransferError) as caught:
        mx.print_lines(rows(3))
    assert caught.value.lines_sent == 1


def test_lost_connection_does_not_wait_for_the_print_timeout(printer):
    printer.drop_on = p.CMD_FLUSH
    start = time.monotonic()
    with MXW01() as mx, pytest.raises(mxw01.TransferError):
        mx.print_lines(rows(10))
    assert time.monotonic() - start < 3


def test_lost_rows_slow_down_the_next_print(printer, monkeypatch):
    monkeypatch.setattr(aio, "PACE_S", 0.001)
    printer.wrong_checksum = True
    mx = AsyncMXW01(min_gap=0)

    async def scenario():
        for _ in range(8):
            with pytest.raises(mxw01.TransferError):
                await mx.print_lines(rows(1))
        await mx.close()

    asyncio.run(scenario())
    assert mx._pace == aio.PACE_MAX_S


def test_waits_for_the_previous_feed(printer):
    printer.states = [2, 2]
    with MXW01() as mx:
        mx.print_lines(rows(2))
    assert sent(printer).count(p.CMD_STATUS) == 3


def test_printer_that_stays_busy(printer, monkeypatch):
    monkeypatch.setattr(aio, "BUSY_TIMEOUT_S", 0.1)
    printer.states = [1] * 50
    with MXW01() as mx, pytest.raises(mxw01.PrinterError, match="busy"):
        mx.print_lines(rows(2))
    assert not printer.data


def test_unanswered_feed_is_an_error(printer):
    printer.mute = {p.CMD_FEED}
    with MXW01() as mx, pytest.raises(mxw01.PrinterOffline):
        mx.feed(3)


def test_threads_can_close_and_reuse(printer):
    mx = MXW01(min_gap=0)
    errors = []

    def work():
        try:
            mx.print_lines(rows(2), feed=0)
        except Exception as err:
            errors.append(err)

    for _ in range(3):
        threads = [threading.Thread(target=work, daemon=True) for _ in range(3)]
        for thread in threads:
            thread.start()
        mx.close()
        for thread in threads:
            thread.join(10)
            assert not thread.is_alive()
    mx.close()
    assert errors == []


def test_discover_inside_a_running_loop(monkeypatch):
    async def scan(timeout, return_adv):
        return {}

    async def notebook():
        return mxw01.discover()

    monkeypatch.setattr(aio.BleakScanner, "discover", scan)
    assert asyncio.run(notebook()) == []
