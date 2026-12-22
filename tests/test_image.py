import sys

import pytest
from PIL import Image

from mxw01 import MXW01, WIDTH_BYTES, image_to_lines, prepare_image
from mxw01.__main__ import main


def dot(x: int, y: int, size=(384, 3)) -> Image.Image:
    image = Image.new("L", size, 255)
    image.putpixel((x, y), 0)
    return image


def test_leftmost_pixel_is_the_low_bit_of_the_first_byte():
    lines = image_to_lines(dot(0, 0), rotate=False)
    assert [len(line) for line in lines] == [WIDTH_BYTES] * 3
    assert lines[0] == b"\x01" + bytes(47)
    assert lines[1] == lines[2] == bytes(48)
    assert image_to_lines(dot(9, 1), rotate=False)[1] == b"\x00\x02" + bytes(46)


def test_rotated_by_default():
    assert image_to_lines(dot(0, 0))[2] == bytes(47) + b"\x80"


def test_narrow_image_is_centered_untouched():
    page = prepare_image(Image.new("L", (100, 10), 0))
    assert page.size == (384, 10)
    black = [x for x in range(384) if page.getpixel((x, 5)) == 0]
    assert black == list(range(142, 242))


def test_wide_image_is_scaled_down():
    assert prepare_image(Image.new("RGB", (768, 200))).size == (384, 100)


def test_transparency_is_paper():
    assert not any(b"".join(image_to_lines(Image.new("RGBA", (384, 4), (0, 0, 0, 0)))))


def test_dithering_is_optional():
    gray = Image.new("L", (384, 8), 100)
    assert len(set(b"".join(image_to_lines(gray)))) > 1
    assert set(b"".join(image_to_lines(gray, dither=False))) == {0xFF}


def test_too_tall_is_refused():
    with pytest.raises(ValueError, match="tall"):
        prepare_image(Image.new("1", (1, 65536)))


def test_print_image_from_a_file(printer, tmp_path):
    path = tmp_path / "dot.png"
    dot(0, 0).save(path)
    with MXW01() as mx:
        mx.print_image(path)
    assert bytes(printer.data) == b"".join(image_to_lines(dot(0, 0)))


def test_cli(printer, tmp_path, capsys):
    path, preview = tmp_path / "in.png", tmp_path / "out.png"
    dot(0, 0).save(path)
    assert main(["print", str(path), "--preview", str(preview)]) == 0
    assert Image.open(preview).size == (384, 3) and printer.connects == 0
    assert main(["print", str(path)]) == 0 and printer.data
    printer.paper = False
    assert main(["status"]) == 0
    assert "paper: empty" in capsys.readouterr().out
    assert main(["print", str(path)]) == 1
    assert "roll is empty" in capsys.readouterr().err
    assert main(["print", "missing.png"]) == 1
    printer.paper = True
    printer.data.clear()
    assert main(["print", str(path), "--preview", ""]) == 1 and not printer.data


def test_sixteen_bit_images_are_scaled(tmp_path):
    gradient = Image.linear_gradient("L").resize((300, 40))
    deep = gradient.convert("I").point(lambda value: value * 257).convert("I;16")
    deep.save(tmp_path / "deep.png")
    assert image_to_lines(tmp_path / "deep.png") == image_to_lines(gradient)
    with pytest.raises(ValueError, match="floating"):
        prepare_image(gradient.convert("F"))


def test_missing_pillow_says_what_to_install(monkeypatch):
    monkeypatch.setitem(sys.modules, "PIL", None)
    with pytest.raises(ImportError, match=r"mxw01\[image\]"):
        image_to_lines("cat.png")
