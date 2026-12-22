from mxw01 import Status
from mxw01 import protocol as p


def test_frame_layout():
    assert p.build_frame(0xA1, b"\x01") == bytes.fromhex("2221a1000100 01 07 ff")


def test_checksums_a_real_printer_echoed_back():
    black = b"\xff" * p.WIDTH_BYTES * 32
    band = b"\xff\x00" * (p.WIDTH_BYTES // 2)
    checker = b"".join((band if y // 8 % 2 == 0 else band[::-1]) for y in range(32))
    assert p.crc8(black) == 0x71
    assert p.crc8(checker) == 0x87


def test_checksum_accumulates_and_sees_a_swap():
    assert p.crc8(b"\x02", p.crc8(b"\x01")) == p.crc8(b"\x01\x02")
    assert p.crc8(b"\x01\x02") != p.crc8(b"\x02\x01")


def test_notification_has_a_single_tail_byte():
    assert p.parse_notification(bytes.fromhex("2221b0000100 01 00")) == (0xB0, b"\x01")


def test_noise_is_ignored():
    for data in (b"", b"\x22\x21", b"hello there", bytes.fromhex("2221a1000a00 01 02")):
        assert p.parse_notification(data) is None


def test_status_fields():
    status = Status.parse(bytes([1, 0, 0, 0x40, 31, 0, 2, 0, 0, 7]))
    assert status is not None
    assert (status.state, status.supply, status.temperature, status.error) == (1, 0x40, 31, 2)
    assert status.paper is False


def test_status_read_from_a_real_printer_without_a_roll():
    status = Status.parse(bytes.fromhex("00000059100001015d0a"))
    assert status is not None and status.paper is False
    assert (status.error, status.error_code, status.temperature) == (1, 1, 16)


def test_short_status_does_not_invent_paper():
    status = Status.parse(bytes(9))
    assert status is not None and status.paper is None
    assert Status.parse(bytes(7)) is None
