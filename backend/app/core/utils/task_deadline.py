"""When the background task that is running will be stopped by its own time limit.

Work that can be left out, such as scoring a trained model, reads it so the task
still has time to save what it already made.
"""

import time
from contextvars import ContextVar
from typing import Optional

_deadline: ContextVar[Optional[float]] = ContextVar("task_deadline", default=None)


def set_time_limit(seconds: float) -> None:
    """The current task is stopped this many seconds from now."""
    _deadline.set(time.monotonic() + seconds)


def seconds_left() -> Optional[float]:
    """Seconds until the current task is stopped; None outside a task with a limit."""
    deadline = _deadline.get()
    return None if deadline is None else deadline - time.monotonic()
