"""Admission policy. Sample system usage, including work outside Auto Magic."""

import time
from dataclasses import dataclass
from threading import Lock

import psutil

from contracts.tasks import BlockedReason

CPU_LIMIT = 85
START_MB = 768
RESERVE_MB = 1024
REASONS = {"cpu": "CPU 使用率过高", "memory": "可用内存不足", "unavailable": "资源采样不可用"}


@dataclass(frozen=True)
class Sample:
    cpu: int | None
    available_mb: int | None
    total_mb: int | None

    def capacity(self, limit: int) -> tuple[int, BlockedReason | None]:
        if self.cpu is None or self.available_mb is None or not self.total_mb:
            return 0, "unavailable"
        if self.cpu >= CPU_LIMIT:
            return 0, "cpu"
        reserve = max(RESERVE_MB, self.total_mb // 10)
        slots = (self.available_mb - reserve) // START_MB
        if slots < 1:
            return 0, "memory"
        return min(slots, limit), None


class Monitor:
    def __init__(self):
        self._lock = Lock()
        self._sample = Sample(None, None, None)
        self._expires = 0.0

    def read(self, *, fresh=False) -> Sample:
        # Always called on a worker. The first non-blocking psutil reading can be a spurious 0.
        with self._lock:
            if fresh or self._expires <= time.monotonic():
                try:
                    cpu = round(psutil.cpu_percent(interval=0.12))
                    memory = psutil.virtual_memory()
                    self._sample = Sample(cpu, memory.available // 2**20, memory.total // 2**20)
                except (psutil.Error, OSError, ValueError, RuntimeError):
                    self._sample = Sample(None, None, None)
                self._expires = time.monotonic() + 0.7
            return self._sample
