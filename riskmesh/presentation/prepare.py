"""
Prepares the full calculations in the background (RiskService.prepare_figures): a few seconds after
the data of a workspace was last changed, and when the web app asks (POST /api/analysis/prepare).
Then the pages with dependence and the customer reports find their figures ready (services/memo.py).

One thread for all workspaces, so it never takes the threads that requests need, and a workspace's
changes in quick succession give one preparation, after the last of them. It only reads (and
remembers); nothing is stored and nothing is audited. A preparation that fails is logged: the page
that asks for the figure calculates it itself and says what is wrong. Off with
`[analysis] prepare = false`.
"""

import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Callable, Dict

log = logging.getLogger(__name__)

DELAY = 3.0   # seconds after the last change before preparing


class Preparer:

    def __init__(self, prepare: Callable[[str], None], delay: float = DELAY):
        """`prepare(workspace)` does the work, in this preparer's thread."""
        self._prepare, self._delay = prepare, delay
        self._pool = ThreadPoolExecutor(1, thread_name_prefix="riskmesh-prepare")
        self._timers: Dict[str, threading.Timer] = {}
        self._lock = threading.Lock()
        self._closed = False

    def soon(self, workspace: str, delay: float = -1.0) -> None:
        """Prepares the workspace after `delay` seconds (the default delay if negative), unless asked again before."""
        with self._lock:
            if self._closed:
                return
            waiting = self._timers.pop(workspace, None)
            if waiting is not None:
                waiting.cancel()
            timer = threading.Timer(self._delay if delay < 0 else delay, self._start, (workspace,))
            timer.daemon = True
            self._timers[workspace] = timer
            timer.start()

    def _start(self, workspace: str) -> None:
        with self._lock:
            self._timers.pop(workspace, None)
            if self._closed:
                return
            self._pool.submit(self._run, workspace)

    def _run(self, workspace: str) -> None:
        try:
            self._prepare(workspace)
        except Exception:   # a page that asks calculates it itself, and says what is wrong
            log.exception("Preparing the full calculations of workspace %r failed", workspace)

    def close(self) -> None:
        with self._lock:
            self._closed = True
            for timer in self._timers.values():
                timer.cancel()
            self._timers.clear()
        self._pool.shutdown(wait=False, cancel_futures=True)
