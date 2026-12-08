"""
Branding: an organisation's own logo on what RiskMesh produces (the customer report, the Excel
workbooks, the web app's charts).

The logo is a PNG or JPEG file named in the configuration ([branding] logo, or logo in a
[workspaces.<id>] table), never a path from a request. It is read when it is used, so replacing the
file needs no restart. It is decoration: it is never part of what a report's fingerprint covers.
"""

import base64
import struct
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Optional, Tuple

MAX_LOGO_BYTES = 1_000_000
MAX_LOGO_PIXELS = 4000  # either side


@dataclass(frozen=True)
class Logo:
    data: bytes
    format: str   # "png" | "jpeg"
    width: int    # pixels
    height: int

    @property
    def mime(self) -> str:
        return f"image/{self.format}"

    def data_uri(self) -> str:
        """For a page that must stay a single self-contained file."""
        return f"data:{self.mime};base64," + base64.b64encode(self.data).decode("ascii")

    def scaled(self, height: int) -> Tuple[int, int]:
        """Width and height for showing it `height` pixels high (never wider than four times that)."""
        w = max(1, round(self.width * height / self.height))
        if w > 4 * height:
            return 4 * height, max(1, round(self.height * 4 * height / self.width))
        return w, height


def _png_size(data: bytes) -> Tuple[int, int]:
    if len(data) < 24 or data[12:16] != b"IHDR":
        raise ValueError("not a valid PNG file")
    w, h = struct.unpack(">II", data[16:24])
    return w, h


def _jpeg_size(data: bytes) -> Tuple[int, int]:
    i = 2
    while i + 9 < len(data):
        if data[i] != 0xFF:
            raise ValueError("not a valid JPEG file")
        marker = data[i + 1]
        if marker == 0xFF:  # fill byte
            i += 1
            continue
        if marker in (0xD8, 0x01) or 0xD0 <= marker <= 0xD7:  # markers without a length
            i += 2
            continue
        length = struct.unpack(">H", data[i + 2:i + 4])[0]
        if 0xC0 <= marker <= 0xCF and marker not in (0xC4, 0xC8, 0xCC):  # start of frame
            h, w = struct.unpack(">HH", data[i + 5:i + 9])
            return w, h
        i += 2 + length
    raise ValueError("not a valid JPEG file (no image size found)")


def parse_logo(data: bytes) -> Logo:
    """Checks the bytes are a PNG or JPEG of a sensible size; raises ValueError if not."""
    if len(data) > MAX_LOGO_BYTES:
        raise ValueError(f"the logo is larger than {MAX_LOGO_BYTES // 1_000_000} MB")
    if data.startswith(b"\x89PNG\r\n\x1a\n"):
        fmt, (w, h) = "png", _png_size(data)
    elif data.startswith(b"\xff\xd8\xff"):
        fmt, (w, h) = "jpeg", _jpeg_size(data)
    else:
        raise ValueError("the logo must be a PNG or JPEG file")
    if not (1 <= w <= MAX_LOGO_PIXELS and 1 <= h <= MAX_LOGO_PIXELS):
        raise ValueError(f"the logo must be between 1 and {MAX_LOGO_PIXELS} pixels on each side (is {w}x{h})")
    return Logo(data, fmt, w, h)


def read_logo(path: str) -> Logo:
    """The logo in a file; raises ValueError if it is missing or not a usable PNG/JPEG."""
    p = Path(path)
    if not p.is_file():
        raise ValueError(f"logo file not found: {path}")
    if p.stat().st_size > MAX_LOGO_BYTES:
        raise ValueError(f"the logo is larger than {MAX_LOGO_BYTES // 1_000_000} MB: {path}")
    try:
        return parse_logo(p.read_bytes())
    except ValueError as e:
        raise ValueError(f"{path}: {e}") from None


def excel_logo(ws: Any, logo: Optional[Logo], anchor: str, height: int = 60) -> None:
    """Puts the logo on a worksheet (openpyxl) at `anchor`, `height` pixels high. Needs no Pillow."""
    if logo is None:
        return
    from openpyxl.drawing.image import Image

    data, fmt = logo.data, logo.format
    width, high = logo.scaled(height)

    class _Picture(Image):  # openpyxl's Image reads files with Pillow; the bytes are checked above
        def __init__(self) -> None:
            self.ref = None
            self.format = fmt
            self.width: int = width
            self.height: int = high

        def _data(self) -> bytes:
            return data

    ws.add_image(_Picture(), anchor)
