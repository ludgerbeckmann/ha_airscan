"""Where does the time of a scan go? Named phases, measured with a monotonic clock (pure Python)."""

from __future__ import annotations

from contextlib import contextmanager
import time
from collections.abc import Iterator

# Order and short names for the log line and the attribute.
ORDER = ("status", "warmup", "job_create", "first_page", "pages", "blank", "pdf", "upload", "paperless")


class Stopwatch:
    """Phases of one scan; the same phase can be added to several times (retries)."""

    def __init__(self) -> None:
        self._start = time.monotonic()
        self.phases: dict[str, float] = {}

    def add(self, name: str, seconds: float) -> None:
        """Add `seconds` to a phase."""
        self.phases[name] = self.phases.get(name, 0.0) + max(0.0, seconds)

    @contextmanager
    def phase(self, name: str) -> Iterator[None]:
        """Measure the time of a block (also when it raises)."""
        start = time.monotonic()
        try:
            yield
        finally:
            self.add(name, time.monotonic() - start)

    @property
    def total(self) -> float:
        """Seconds since the stopwatch was created."""
        return time.monotonic() - self._start

    def as_dict(self) -> dict[str, float]:
        """Rounded seconds per phase (in a fixed order) and the total."""
        out = {k: round(self.phases[k], 1) for k in ORDER if k in self.phases}
        out.update({k: round(v, 1) for k, v in self.phases.items() if k not in out})
        out["total"] = round(self.total, 1)
        return out

    def line(self) -> str:
        """One readable line for the log."""
        d = self.as_dict()
        total = d.pop("total")
        return ", ".join(f"{k} {v:.1f} s" for k, v in d.items()) + f" | total {total:.1f} s"
