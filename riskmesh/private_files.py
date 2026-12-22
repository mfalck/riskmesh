"""
Files only their owner may read: the data, its lock, SQLite databases and sandboxes, backups, the
audit signing key and the configuration (coremesh.files).
"""

from coremesh.files import make_private, make_private_if_exists

__all__ = ["make_private", "make_private_if_exists"]
