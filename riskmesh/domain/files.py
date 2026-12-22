"""
Files on disk (coremesh.files).

Reading a user's file with a limit: never more than the limit (plus one byte to know it is exceeded)
gets into memory. The limits are those of the API, so the command line, the desktop app and the API
accept the same files.

Writing a file with secrets (a backup, a signing key, the configuration): whole or not at all, and
readable only by its owner.
"""

from coremesh.files import read_at_most, write_private

MAX_UPLOAD_BYTES = 20_000_000    # CSV and Excel files: scans, findings, workbooks
MAX_IMPORT_BYTES = 200_000_000   # a JSON export to import (it can carry the raw archive)

__all__ = ["MAX_IMPORT_BYTES", "MAX_UPLOAD_BYTES", "read_at_most", "write_private"]
