"""Time semantics for the algorithmic lab.

Every observation carries several clocks. Mixing them is the usual source of
look-ahead bias, so each one has its own name and a single meaning:

* exchange_ts_ms   - when the venue says the event happened (venue clock).
* receive_ts_ms    - when this system received the event (local clock).
* available_ts_ms  - the earliest moment a decision may use the event:
                     max(exchange_ts_ms, receive_ts_ms). A late-arriving event
                     is not visible before it was received, whatever its
                     exchange timestamp says.
* decision_ts_ms   - the grid time t at which an algorithm decides. Only data
                     with available_ts_ms <= t may be read.
* execution_ts_ms  - the available_ts of the first observation on the venue
                     strictly after decision_ts. Entries never use the price
                     at decision time or the open of the candle that produced
                     the signal.
"""
from __future__ import annotations

from bisect import bisect_left, bisect_right

TIME_UNIT_MS = 1  # all internal times are integer milliseconds


def available_ts(exchange_ts_ms: int, receive_ts_ms: int) -> int:
    return max(int(exchange_ts_ms), int(receive_ts_ms))


def first_index_after(avail: list[int], decision_ts_ms: int) -> int:
    """Index of the first observation with available_ts strictly after the decision time."""
    return bisect_right(avail, decision_ts_ms)


def last_index_at_or_before(avail: list[int], t_ms: int) -> int:
    """Index of the last observation with available_ts <= t, or -1."""
    return bisect_right(avail, t_ms) - 1


def first_index_at_or_after(avail: list[int], t_ms: int) -> int:
    return bisect_left(avail, t_ms)
