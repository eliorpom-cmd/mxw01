"""Command line: mxw01 scan | status | print | feed"""

from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence

from . import MXW01, PrinterError, discover, prepare_image
from .aio import DEFAULT_FEED, DEFAULT_INTENSITY


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="mxw01", description="Drive an MXW01 thermal printer.")
    parser.add_argument("--address", help="use this printer instead of the first one found")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("scan", help="list the printers in range")
    commands.add_parser("status", help="show paper, temperature and errors")
    printing = commands.add_parser("print", help="print an image file")
    printing.add_argument("image")
    printing.add_argument("--no-dither", action="store_true", help="plain black and white")
    printing.add_argument("--top-first", action="store_true", help="do not turn the image around")
    printing.add_argument("--feed", type=int, default=DEFAULT_FEED, help="units of about 1.5 mm")
    printing.add_argument("--intensity", type=int, default=DEFAULT_INTENSITY, help="0 to 192")
    printing.add_argument(
        "--preview", metavar="PNG", help="write what would be printed to a file, print nothing"
    )
    feeding = commands.add_parser("feed", help="advance the paper")
    feeding.add_argument("units", type=int, nargs="?", default=DEFAULT_FEED)
    return parser


def _run(args: argparse.Namespace) -> None:
    if args.command == "scan":
        printers = discover()
        for found in printers:
            print(f"{found.address}  {found.name}  {found.rssi} dBm")
        if not printers:
            raise PrinterError("no MXW01 in range. Press its button to wake it.")
        return
    if args.command == "print" and args.preview is not None:
        prepare_image(args.image, dither=not args.no_dither).save(args.preview)
        return
    with MXW01(args.address) as printer:
        if args.command == "status":
            status = printer.status()
            paper = {True: "loaded", False: "empty", None: "unknown"}[status.paper]
            print(f"paper: {paper}\nhead: {status.temperature} C\nraw: {status.raw.hex()}")
        elif args.command == "print":
            printer.print_image(
                args.image,
                dither=not args.no_dither,
                rotate=not args.top_first,
                feed=args.feed,
                intensity=args.intensity,
            )
        else:
            printer.feed(args.units)


def main(argv: Sequence[str] | None = None) -> int:
    try:
        _run(_parser().parse_args(argv))
    except (PrinterError, OSError, ValueError, ImportError) as err:
        print(f"mxw01: {err}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
    return 0


if __name__ == "__main__":
    sys.exit(main())
