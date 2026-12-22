# mxw01

A Python driver for the **MXW01**, the cheap 58 mm Bluetooth "cat printer".

A driver for this printer can report success with nothing on the paper. This one is built to avoid that:

- **It knows when the paper is out.** An empty roll does not always raise the printer's error flag, and the printer can then accept a job and print nothing. `mxw01` reads both the paper byte and the flag before each print, and refuses if either says the roll is empty.
- **It checks that every print arrived whole.** Image data is sent over Bluetooth without any acknowledgement. The printer returns a checksum at the end, and `mxw01` compares it.

Works on macOS, Linux and Windows, wherever [bleak](https://github.com/hbldh/bleak) does. Python 3.10 or later.

## Install

```bash
pip install "mxw01[image]"
```

Without `[image]` you skip Pillow and can only send rows that are already 1-bit.

## Print something

Press the printer's button to wake it, then:

```bash
mxw01 scan
mxw01 status
mxw01 print cat.png
mxw01 print cat.png --preview out.png   # see the result without using paper
```

[docs/test-page.png](docs/test-page.png) is a 2 cm test page.

Or from Python:

```python
from mxw01 import MXW01, PrinterNoPaper

with MXW01() as printer:
    try:
        printer.print_image("cat.png")
    except PrinterNoPaper:
        print("Put a new roll in")
```

`print_image` returns once the printer has confirmed the whole image. Images wider than 384 pixels are scaled down. Narrower ones are centered and keep their exact pixels, so QR codes stay sharp.

## API

`MXW01(address=None, min_gap=20.0)` uses the first printer it finds unless you give an address. `min_gap` is the least number of seconds between two prints, so the head can cool.

| Call | What it does |
| :-- | :-- |
| `discover()` | List the printers in range |
| `printer.status()` | Paper, head temperature, supply, error flag |
| `printer.print_image(image)` | Print a Pillow image or a file |
| `printer.print_lines(rows)` | Print raw rows: 48 bytes each, 1 is black, leftmost pixel in the low bit |
| `printer.feed(units)` | Advance the paper, about 1.5 mm per unit |
| `printer.keepalive()` | Stop the printer from falling asleep |
| `printer.open()`, `printer.close()` | Done for you by `with` |

Using asyncio? `AsyncMXW01` has the same methods with `await`, and `discover_async()` replaces `discover()`.

### Errors

All of them are `PrinterError`. If `error.lines_sent` is 0, nothing reached the paper and you can safely try again.

| Error | Meaning |
| :-- | :-- |
| `PrinterOffline` | Off, asleep, out of range, or connected to another device |
| `PrinterNoPaper` | The roll is empty |
| `PrinterTooHot` | The head is above 38 °C. Wait a little |
| `TransferError` | The print started but was not confirmed |

## Good to know

- **It falls asleep after about ten minutes** without a connection, and only its button wakes it. For a printer that must stay ready, keep one `MXW01` open and call `keepalive()` every five minutes. This uses no paper.
- **One connection at a time.** If the printer is not found, close the phone app first.
- **The paper is checked before each print, not during it.** If the roll may have run out half way, call `status()` afterwards.
- **Images come out bottom first**, so they read the right way up once torn off. Pass `rotate=False` to print the top first.
- Only the MXW01 is supported. Other cat printers (GB01, GT01, MX05, MX06...) speak another protocol: see [rbaron/catprinter](https://github.com/rbaron/catprinter).

## The protocol

The printer has no documentation. [docs/protocol.md](docs/protocol.md) describes what it really does, and how each fact was measured. Use it to write a driver in another language. In JavaScript there is already [mxw01-thermal-printer](https://github.com/clementvp/mxw01-thermal-printer).

This driver comes from [print-on-my-desk](https://github.com/eliorpom-cmd/print-on-my-desk), which lets strangers print messages on a printer at home.

## Contributing

```bash
uv sync
uv run pytest
```

The tests replace Bluetooth with a fake printer, so you do not need the hardware. If your printer behaves differently, open an issue with the output of `mxw01 status` and the text on its label.

## License

[MIT](LICENSE)
