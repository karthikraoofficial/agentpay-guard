"""A per-key sliding-window limit kept in this API process (#377).

For cheap protection of an action that reaches outside, such as the webhook test ping.
It is per process, not shared: with several API workers the limit is that many times
higher, which is fine for this use. A limit that must hold across workers (#385) belongs
in Postgres instead."""

import threading
from collections import defaultdict, deque
from datetime import datetime, timedelta


class RateWindow:
    def __init__(self, limit: int, window: timedelta) -> None:
        self._limit = limit
        self._window = window
        self._seen: defaultdict[str, deque[datetime]] = defaultdict(deque)
        self._lock = threading.Lock()

    def take(self, key: str, now: datetime) -> int | None:
        """Record one use of `key`. None if allowed; otherwise the whole seconds to wait
        (at least 1) until a use is free again, with nothing recorded."""
        with self._lock:
            seen = self._seen[key]
            while seen and now - seen[0] >= self._window:
                seen.popleft()
            if len(seen) >= self._limit:
                return max(1, int((seen[0] + self._window - now).total_seconds()) + 1)
            seen.append(now)
            return None
