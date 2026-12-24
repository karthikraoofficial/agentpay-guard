"""The per-Tenant limit on Decisions a minute (#385): one counter per Tenant per UTC
minute, kept in Postgres so it holds across API workers. A fixed window, not a sliding
one: simple to count in one statement, and it can allow up to twice the limit across a
minute's edge, which is fine for a safety net."""

from datetime import datetime

WINDOW_SECONDS = 60
# Counter rows older than this many windows are dropped as a new window opens.
KEEP_WINDOWS = 60


def window_of(now: datetime) -> tuple[int, int]:
    """The minute `now` falls in (whole minutes since the epoch) and the whole seconds
    until the next one starts, at least 1."""
    seconds = int(now.timestamp())
    window = seconds // WINDOW_SECONDS
    return window, (window + 1) * WINDOW_SECONDS - seconds
