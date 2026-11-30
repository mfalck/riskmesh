"""
Limits how often someone can guess a password.

The attempts are in a small SQLite file that all workers of one server share (`riskmesh serve`
makes it), or in memory for one process. It is separate from the risk data: a wrong password should
never write to that. With several servers, each has its own limits.

An attempt is counted before the password is checked, in one transaction, so guesses that are sent
at the same time (also to different workers) cannot get past a limit together.
"""

import hashlib
import ipaddress
import os
import sqlite3
import threading
import time
import uuid
from dataclasses import dataclass
from typing import List, Tuple

from fastapi import HTTPException

PATH_VARIABLE = "RISKMESH_ATTEMPTS_DB"

# (failed attempts, seconds)
PER_USER_AND_ADDRESS = (5, 60)
PER_USER = (50, 900)      # from any address. Not lower: anyone can use it to lock a user out for a while
PER_ADDRESS = (100, 900)  # many users from one address. Not lower: an office or a proxy can be one address
KEEP_SECONDS = 900


def network(host: str) -> str:
    """The address to count by: an IPv6 user normally has a whole /64 network."""
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return host
    if isinstance(address, ipaddress.IPv6Address):
        if address.ipv4_mapped:
            return str(address.ipv4_mapped)
        return str(ipaddress.ip_network((address, 64), strict=False))
    return str(address)


@dataclass
class Attempt:
    id: str
    own_key: str  # this user from this address


class AttemptLimiter:

    def __init__(self, path: str = ""):
        self._lock = threading.Lock()
        self._db = sqlite3.connect(path or ":memory:", timeout=10, isolation_level=None, check_same_thread=False)
        with self._lock:
            self._db.execute("CREATE TABLE IF NOT EXISTS attempts (id TEXT, key TEXT, at REAL)")
            self._db.execute("CREATE INDEX IF NOT EXISTS attempts_key ON attempts (key, at)")

    @classmethod
    def shared(cls) -> "AttemptLimiter":
        return cls(os.environ.get(PATH_VARIABLE, ""))

    @staticmethod
    def _key(*parts: str) -> str:
        return hashlib.sha256("\0".join(parts).encode("utf-8", "surrogatepass")).hexdigest()  # no names in the file

    def begin(self, workspace: str, username: str, host: str) -> Attempt:
        """Counts an attempt. Raises 429 if there have been too many. Call succeeded() if it was right."""
        user, where = username.strip().casefold(), network(host)
        attempt = Attempt(uuid.uuid4().hex, self._key("user+address", workspace, user, where))
        rules: List[Tuple[str, Tuple[int, int]]] = [
            (attempt.own_key, PER_USER_AND_ADDRESS),
            (self._key("user", workspace, user), PER_USER),
            (self._key("address", where), PER_ADDRESS)]
        now = time.time()
        with self._lock:
            self._db.execute("BEGIN IMMEDIATE")  # also keeps other workers out
            try:
                self._db.execute("DELETE FROM attempts WHERE at < ? OR at > ?", (now - KEEP_SECONDS, now + 60))
                for key, (limit, seconds) in rules:
                    count, = self._db.execute("SELECT count(*) FROM attempts WHERE key = ? AND at > ?",
                                              (key, now - seconds)).fetchone()
                    if count >= limit:
                        raise HTTPException(429, "Too many failed attempts; wait and try again.",
                                            headers={"Retry-After": str(seconds)})
                self._db.executemany("INSERT INTO attempts VALUES (?, ?, ?)", [(attempt.id, key, now) for key, _ in rules])
            finally:
                self._db.execute("COMMIT")
        return attempt

    def succeeded(self, attempt: Attempt) -> None:
        """The password was right: this attempt, and the user's earlier mistakes from this address, do not count."""
        with self._lock:
            self._db.execute("DELETE FROM attempts WHERE id = ? OR key = ?", (attempt.id, attempt.own_key))

    def close(self) -> None:
        with self._lock:
            self._db.close()
