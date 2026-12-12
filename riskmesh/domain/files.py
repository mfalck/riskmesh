"""
Files on disk.

Reading a user's file with a limit: never more than the limit (plus one byte to know it is exceeded)
gets into memory. The limits are those of the API, so the command line, the desktop app and the API
accept the same files.

Writing a file with secrets (a backup, a signing key, the configuration): whole or not at all, and
readable only by its owner.
"""

import os
import tempfile
from pathlib import Path
from typing import Union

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


def write_private(path: Union[str, Path], content: bytes, overwrite: bool = False, what: str = "") -> Path:
    """Writes `content` whole or not at all, readable only by its owner.

    It goes to a new temporary file in the same folder (created 0o600 on POSIX) and then takes the
    name in one step, so no half-written file is ever under it and an old file's permissive mode is
    never kept. A symbolic link at the path is never followed or replaced. Without `overwrite` an
    existing file is kept: the name is taken with a hard link, which fails if it is there. On Windows
    the mode only sets the read-only flag; the file gets the folder's permissions (your user folder,
    e.g. %APPDATA%, is private; another folder may not be). `what` names the file in errors ("a key").
    """
    path = Path(path)
    through = f"{path} is a symbolic link; RiskMesh does not write {what + ' ' if what else ''}through it"
    exists = f"{path} already exists" + ("" if overwrite else " (use --force to overwrite)")
    if path.is_symlink():
        raise FileExistsError(through)
    if os.path.lexists(path) and not overwrite:
        raise FileExistsError(exists)
    if path.is_dir():
        raise IsADirectoryError(f"{path} is a folder")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, tmp = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=path.parent)
    try:
        with os.fdopen(fd, "wb") as f:
            os.chmod(tmp, 0o600)   # mkstemp already does on POSIX; says so for readers
            f.write(content)
            f.flush()
            os.fsync(f.fileno())
        if overwrite:
            if path.is_symlink():   # checked again just before the name changes
                raise FileExistsError(through)
            os.replace(tmp, path)   # replaces a link itself, never the file it points to
        else:
            try:
                os.link(tmp, path)  # fails if anything, a link included, has the name meanwhile
            except FileExistsError:
                raise FileExistsError(exists) from None
            except OSError:         # no hard links here (e.g. FAT): checked once more, then renamed
                if os.path.lexists(path):
                    raise FileExistsError(exists) from None
                os.replace(tmp, path)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)
    return path


def create_private(path: Union[str, Path]) -> bool:
    """Creates an empty file readable only by its owner, if nothing has the name; True if it did."""
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    except FileExistsError:
        return False
    os.close(fd)
    return True
