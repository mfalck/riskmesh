"""
Reading a JSON file that is data (an export to import, a backup to restore): one meaning, or an error.

Python's own reader takes the last of two values with the same name, so a file can show a reviewer one
value and store another, and it reads NaN, Infinity and numbers too large for a float (1e400 becomes
infinity), which RiskMesh cannot calculate with or send again as JSON. Every place that reads such a
file (API, command line, desktop app) uses loads_object().
"""

import json
import math
from collections import Counter
from typing import Any, Dict, List, Tuple

from .errors import ValidationError

MAX_DEPTH = 100  # an export is a few levels deep; the limit must not depend on the size of the stack


def _short(text: Any) -> str:
    text = str(text)
    return repr(text if len(text) <= 60 else text[:57] + "...")


def _once(pairs: List[Tuple[str, Any]]) -> Dict[str, Any]:
    out = dict(pairs)
    if len(out) != len(pairs):
        name = next(k for k, n in Counter(k for k, _ in pairs).items() if n > 1)
        raise ValueError(f"the name {_short(name)} is used twice in the same object, so one of its values "
                         "would be lost")
    return out


def _not_a_number(name: str) -> Any:
    raise ValueError(f"{name} is not a number that can be used")


def _real(value: str) -> float:
    number = float(value)
    if not math.isfinite(number):
        raise ValueError(f"the number {_short(value)} is too large")
    return number


def _depth(data: Any) -> int:
    """How many objects and lists are inside each other (without recursion)."""
    deepest, stack = 0, [(data, 1)]
    while stack:
        value, level = stack.pop()
        if isinstance(value, dict):
            value = list(value.values())
        if isinstance(value, list):
            deepest = max(deepest, level)
            if level <= MAX_DEPTH:
                stack.extend((v, level + 1) for v in value if isinstance(v, (dict, list)))
    return deepest


def loads_object(content: Any, what: str = "The file") -> Dict[str, Any]:
    """The JSON object in `content` (bytes in UTF-8, with or without a byte order mark, or text)."""
    if isinstance(content, (bytes, bytearray)):
        try:
            content = bytes(content).decode("utf-8-sig")
        except UnicodeDecodeError as e:
            raise ValidationError(f"{what} is not UTF-8 text.") from e
    try:
        data = json.loads(content, object_pairs_hook=_once, parse_constant=_not_a_number, parse_float=_real)
    except json.JSONDecodeError as e:
        raise ValidationError(f"{what} is not valid JSON (line {e.lineno}, column {e.colno}: {e.msg}).") from e
    except RecursionError as e:
        raise ValidationError(f"{what} has too many levels inside each other.") from e
    except ValueError as e:  # from the hooks
        raise ValidationError(f"{what} cannot be used: {e}.") from e
    if _depth(data) > MAX_DEPTH:
        raise ValidationError(f"{what} has too many levels inside each other (more than {MAX_DEPTH}).")
    if not isinstance(data, dict):
        raise ValidationError(f"{what} must be a JSON object ({{ ... }}).")
    return data
