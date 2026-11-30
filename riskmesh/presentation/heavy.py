"""
Runs heavy calculations in a few threads, so that they do not stop all other requests.

Only for endpoints that read data (an analysis may store its own run). Endpoints that change data
stay on the event loop, where they run one at a time, exactly as before.
"""

import asyncio
import contextvars
import functools
import inspect
import threading
from concurrent.futures import ThreadPoolExecutor
from typing import Any, Callable, Dict

from fastapi import HTTPException

MAX_WAITING = 40           # running and waiting; more are refused at once
MAX_WAITING_PER_USER = 15  # so one user cannot take every place (a page can ask for several figures at once)


class HeavyWork:

    def __init__(self, user: Callable[[], str], threads: int):
        """`threads`: how many calculations run at the same time, per worker process."""
        self._user = user
        self._pool = ThreadPoolExecutor(threads, thread_name_prefix="riskmesh-calc")
        self._lock = threading.Lock()
        self._active: Dict[str, int] = {}

    def _enter(self, user: str) -> None:
        with self._lock:
            mine = self._active.get(user, 0)
            if mine >= MAX_WAITING_PER_USER or sum(self._active.values()) >= MAX_WAITING:
                raise HTTPException(503, "Too many calculations are running. Try again in a moment.",
                                    headers={"Retry-After": "10"})
            self._active[user] = mine + 1

    def _leave(self, user: str) -> None:
        with self._lock:
            self._active[user] -= 1
            if not self._active[user]:
                del self._active[user]

    def __call__(self, fn: Callable[..., Any]) -> Callable[..., Any]:
        """Makes an ordinary function an endpoint that runs in the pool (put it directly above the function)."""
        assert not inspect.iscoroutinefunction(fn), f"{fn.__name__} must be an ordinary function"

        @functools.wraps(fn)
        async def endpoint(*args: Any, **kwargs: Any) -> Any:
            user = self._user()
            self._enter(user)
            context = contextvars.copy_context()  # the request's workspace and user
            try:
                future = self._pool.submit(context.run, functools.partial(fn, *args, **kwargs))
            except BaseException:
                self._leave(user)
                raise
            # a place is free when the calculation is really over, also if the client has gone away
            future.add_done_callback(lambda _: self._leave(user))
            return await asyncio.wrap_future(future)
        return endpoint

    def close(self) -> None:
        self._pool.shutdown(wait=True, cancel_futures=True)
