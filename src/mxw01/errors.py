"""Everything that can go wrong with the printer."""

from __future__ import annotations


class PrinterError(Exception):
    """Base class.

    `lines_sent` counts the image rows that went out, or may have. At 0 nothing was
    printed, so the job can be sent again without any risk of printing it twice.
    """

    lines_sent: int = 0


class PrinterOffline(PrinterError):
    """Not reachable: switched off, out of range, held by another device, or asleep.

    After about ten minutes without a connection the printer falls asleep, and only its
    button wakes it.
    """


class PrinterNoPaper(PrinterError):
    """The roll is empty.

    Without this check the printer accepts the job, returns the right checksum, and
    prints nothing.
    """


class PrinterTooHot(PrinterError):
    """The print head is too warm to start. Wait and try again."""


class TransferError(PrinterError):
    """The print started and could not be confirmed as complete."""
