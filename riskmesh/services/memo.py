"""
Remembered results of heavy calculations, so that a figure asked for again (another page, the same
page again, a customer report after browsing) is not calculated again.

A result is remembered under a key that is a fingerprint of everything it depends on: what was
asked (engine, years, seed, ...), exactly the data the calculation reads, and the engines' versions
(see RiskService._remembered). Changed data gives another key, so nothing has to be forgotten when
data changes, and a remembered result is always the one the calculation would give now. Only
repeatable calculations are remembered (not Monte Carlo without a seed).

The same key gives the same result whoever asks, so one memory serves the whole process. A
calculation that is already running for a key is waited for, not started again: a page that asks
while the server prepares that figure in the background (see prepare_figures) gets it when it is
ready. Each caller gets its own copy, which it may change.
"""

import copy
import threading
from collections import OrderedDict
from typing import Any, Callable, Dict

SIZE = 48   # results kept, the least recently used is forgotten first


class Memo:

    def __init__(self, size: int = SIZE):
        self._size = size
        self._data: OrderedDict[str, Any] = OrderedDict()
        self._running: Dict[str, threading.Event] = {}
        self._lock = threading.Lock()

    def get(self, key: str, calculate: Callable[[], Any]) -> Any:
        """The result for key: remembered, or calculated now (once, also if several ask at once)."""
        while True:
            with self._lock:
                if key in self._data:
                    self._data.move_to_end(key)
                    return copy.deepcopy(self._data[key])
                running = self._running.get(key)
                if running is None:
                    running = self._running[key] = threading.Event()
                    mine = True
                else:
                    mine = False
            if not mine:
                running.wait()
                continue   # remembered now, or the calculation failed and this caller tries itself
            try:
                value = calculate()
            except BaseException:
                with self._lock:
                    self._running.pop(key).set()
                raise
            with self._lock:
                self._data[key] = value
                while len(self._data) > self._size:
                    self._data.popitem(last=False)
                self._running.pop(key).set()
            return copy.deepcopy(value)

    def __contains__(self, key: str) -> bool:
        with self._lock:
            return key in self._data

    def clear(self) -> None:
        with self._lock:
            self._data.clear()


MEMO = Memo()
