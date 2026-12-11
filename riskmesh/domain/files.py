"""
Reading a user's file from disk with a limit: never more than the limit (plus one byte to know it is
exceeded) gets into memory. The limits are those of the API, so the command line, the desktop app and
the API accept the same files.
"""

from .errors import ValidationError

MAX_UPLOAD_BYTES = 20_000_000    # CSV and Excel files: scans, findings, workbooks
MAX_IMPORT_BYTES = 200_000_000   # a JSON export to import (it can carry the raw archive)


def read_at_most(path: str, limit: int, what: str = "The file") -> bytes:
    """The file's content; ValidationError if it is larger than `limit` bytes."""
    with open(path, "rb") as f:
        content = f.read(limit + 1)
    if len(content) > limit:
        raise ValidationError(f"{what} is larger than {limit / 1_000_000:g} MB.")
    return content
