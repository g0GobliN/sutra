"""The README logo must stay a fresh, absolute raw URL backed by real assets.

PyPI renders the project page logo from the README's top image and caches
images by URL. These checks keep the image pointing at an existing crisp
block-mark tile under a cache-busted filename, with the canonical 512 tile and
vector master present alongside it.
"""

from __future__ import annotations

import pathlib
import re
import struct

ROOT = pathlib.Path(__file__).resolve().parent.parent
LOGO_DIR = ROOT / "public" / "logo"
IMAGE = re.compile(r'<img\s+[^>]*src="([^"]+)"[^>]*alt="([^"]+)"', re.IGNORECASE)
MARK = "M0 3H19V8H14V18H23V12H28V33H0Z"
SQUARE = "M23 0H31V8H23Z"


def _png_size(path: pathlib.Path) -> tuple[int, int]:
    data = path.read_bytes()
    assert data[:8] == b"\x89PNG\r\n\x1a\n"
    assert data[12:16] == b"IHDR"
    return struct.unpack(">II", data[16:24])


def _readme_logo() -> tuple[str, str]:
    readme = (ROOT / "README.md").read_text(encoding="utf-8")
    match = IMAGE.search(readme)
    assert match is not None, "README top image is missing"
    return match.group(1), match.group(2)


def test_readme_logo_uses_a_cache_busting_absolute_raw_url() -> None:
    src, alt = _readme_logo()
    prefix = "https://raw.githubusercontent.com/g0GobliN/sutra/main/public/logo/"
    assert src.startswith(prefix), src
    assert src == prefix + "sutra-logo-v2.png"
    name = src.removeprefix(prefix)
    assert (LOGO_DIR / name).is_file()
    lowered = alt.lower()
    assert "block mark" in lowered and "black tile" in lowered


def test_logo_assets_are_the_block_mark_on_the_ink_tile() -> None:
    assert _png_size(LOGO_DIR / "sutra-logo.png") == (512, 512)
    width, height = _png_size(LOGO_DIR / "sutra-logo-v2.png")
    assert width == height and width >= 1024

    svg = (LOGO_DIR / "sutra-logo.svg").read_text(encoding="utf-8")
    assert svg.startswith("<svg ")
    assert 'viewBox="0 0 512 512"' in svg
    assert 'fill="#07080d"' in svg
    assert MARK in svg and SQUARE in svg
    assert (LOGO_DIR / "README.md").is_file()
