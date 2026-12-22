"""
Limits how often someone can guess a password (coremesh.http.attempts).

The attempts are in a small SQLite file that all workers of one server share (`riskmesh serve` makes
it), or in memory for one process. It is separate from the risk data: a wrong password should never
write to that. Counts are kept per workspace.
"""

import os

from coremesh.http import attempts as _core
from coremesh.http.attempts import KEEP_SECONDS, PER_ADDRESS, PER_USER, PER_USER_AND_ADDRESS, Attempt, network

PATH_VARIABLE = "RISKMESH_ATTEMPTS_DB"


class AttemptLimiter(_core.AttemptLimiter):

    @classmethod
    def shared(cls) -> "AttemptLimiter":
        return cls(os.environ.get(PATH_VARIABLE, ""))


__all__ = ["KEEP_SECONDS", "PATH_VARIABLE", "PER_ADDRESS", "PER_USER", "PER_USER_AND_ADDRESS", "Attempt",
           "AttemptLimiter", "network"]
