"""A very small PDF writer for tests: lines of text and tables with ruled cells (invented content only)."""
from typing import List, Sequence, Tuple, Union

Item = Union[str, Tuple[str, Sequence[Sequence[str]], Sequence[int]]]


def _escape(text: str) -> bytes:
    raw = text.encode("cp1252", errors="replace")
    return raw.replace(b"\\", b"\\\\").replace(b"(", b"\\(").replace(b")", b"\\)")


def _page(items: Sequence[Item]) -> bytes:
    out: List[bytes] = [b"0.5 w"]
    y = 800.0
    for item in items:
        if isinstance(item, str):
            out.append(b"BT /F1 10 Tf 50 %.1f Td (" % y + _escape(item) + b") Tj ET")
            y -= 16
            continue
        _, rows, widths = item
        height = 22
        for row in rows:
            x = 50.0
            for cell, w in zip(row, widths):
                out.append(b"%.1f %.1f %d %d re S" % (x, y - height, w, height))
                out.append(b"BT /F1 7 Tf %.1f %.1f Td (" % (x + 3, y - 14) + _escape(cell) + b") Tj ET")
                x += w
            y -= height
        y -= 16
    return b"\n".join(out)


def make_pdf(pages: Sequence[Sequence[Item]]) -> bytes:
    """pages: per page a list of text lines (str) and tables ("table", rows, column widths)."""
    objects: List[bytes] = []
    n = len(pages)
    kids = " ".join(f"{4 + 2 * i} 0 R" for i in range(n))
    objects.append(b"<< /Type /Catalog /Pages 2 0 R >>")
    objects.append(f"<< /Type /Pages /Kids [{kids}] /Count {n} >>".encode())
    objects.append(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica /Encoding /WinAnsiEncoding >>")
    for i, items in enumerate(pages):
        stream = _page(items)
        objects.append(f"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 595 842] /Resources << /Font << /F1 3 0 R >> >> "
                       f"/Contents {5 + 2 * i} 0 R >>".encode())
        objects.append(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
    body = b"%PDF-1.4\n"
    offsets = []
    for number, obj in enumerate(objects, start=1):
        offsets.append(len(body))
        body += b"%d 0 obj\n" % number + obj + b"\nendobj\n"
    xref = len(body)
    body += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1)
    body += b"".join(b"%010d 00000 n \n" % o for o in offsets)
    body += b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    return body
