"""Constant-space writer timing and a thread-safe snapshot of the active stage."""
from __future__ import annotations

from contextlib import contextmanager
from functools import wraps
import threading
from time import perf_counter


class RecordingPerformance:
    """One session writer records stages; the capture thread may inspect them.

    Retains only count/sum/maximum per named stage, never per-frame samples.
    Durations are wall time and include scheduling and OS caching, not fsync.
    """
    def __init__(self):
        self._lock = threading.Lock()
        self._stages: dict[str, tuple[int, float, float]] = {}
        self._active: tuple[str, float] | None = None
        self._last_activity = perf_counter()

    @contextmanager
    def measure(self, stage: str):
        started = perf_counter()
        with self._lock:
            previous = self._active
            self._active = (stage, started)
        try:
            yield
        finally:
            ended = perf_counter()
            elapsed = max(0.0, ended - started)
            with self._lock:
                count, total, maximum = self._stages.get(stage, (0, 0.0, 0.0))
                self._stages[stage] = (count + 1, total + elapsed, max(maximum, elapsed))
                self._active = previous
                self._last_activity = ended

    def snapshot(self) -> dict:
        with self._lock:
            now = perf_counter()
            return {
                'stages': {
                    stage: {'count': count, 'mean_ms': total * 1000 / count,
                            'max_ms': maximum * 1000, 'total_ms': total * 1000}
                    for stage, (count, total, maximum) in self._stages.items()
                },
                'active': ({'stage': self._active[0],
                            'elapsed_ms': max(0.0, now - self._active[1]) * 1000}
                           if self._active else None),
                'idle_ms': max(0.0, now - self._last_activity) * 1000 if self._active is None else 0.0,
            }


def recording_stage(stage: str):
    """Measure a RecordingSession method, including exceptions and nested stages."""
    def decorate(function):
        @wraps(function)
        def measured(self, *args, **kwargs):
            with self.performance.measure(stage):
                return function(self, *args, **kwargs)
        return measured
    return decorate
