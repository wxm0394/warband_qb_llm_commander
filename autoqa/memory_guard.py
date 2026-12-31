"""32-bit Virtual Memory (`VmSize`) and 30-day periodic cold-restart circuit breaker.

Implements Blueprint Section 1.4:
- Polls `/proc/<pid>/status` for `VmSize:` (in kB) to stay safely below the 32-bit
  4 GiB virtual address limit and native Linux texture-cache fragmentation crashes.
- Triggers a clean F12 quicksave + cold process restart when `VmSize > 2.6 GiB`
  OR `days_since_restart >= 30`.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path

DEFAULT_VM_LIMIT_GIB = 2.6
DEFAULT_MAX_DAYS_PER_PROCESS = 30
_VMSIZE_RE = re.compile(r"^VmSize:\s*(\d+)\s*kB\s*$", re.MULTILINE)


@dataclass(frozen=True)
class CircuitBreakerDecision:
    should_restart: bool
    reason: str
    vm_size_gib: float | None
    days_since_restart: int


def parse_vmsize_kb(status_text: str) -> int | None:
    """Extract `VmSize` in KiB from Linux `/proc/<pid>/status` contents."""
    m = _VMSIZE_RE.search(status_text)
    if not m:
        return None
    return int(m.group(1))


def read_process_vmsize_gib(pid: int, proc_root: Path = Path("/proc")) -> float | None:
    """Read live `VmSize` in GiB for `pid` from `/proc/<pid>/status`."""
    if pid <= 0:
        return None
    status_path = proc_root / str(pid) / "status"
    try:
        text = status_path.read_text(encoding="utf-8", errors="ignore")
    except (FileNotFoundError, ProcessLookupError, PermissionError, OSError):
        return None
    kb = parse_vmsize_kb(text)
    if kb is None:
        return None
    return kb / (1024.0 * 1024.0)


class MemoryCircuitBreaker:
    """Evaluates whether the 32-bit Warband worker should quicksave and cold-restart."""

    def __init__(
        self,
        vm_limit_gib: float = DEFAULT_VM_LIMIT_GIB,
        max_days_per_process: int = DEFAULT_MAX_DAYS_PER_PROCESS,
    ) -> None:
        self.vm_limit_gib = vm_limit_gib
        self.max_days_per_process = max_days_per_process
        self.last_restart_day: int = 0

    def record_restart(self, current_day: int) -> None:
        self.last_restart_day = current_day

    def evaluate(
        self,
        current_day: int,
        vm_size_gib: float | None,
    ) -> CircuitBreakerDecision:
        days_elapsed = max(0, current_day - self.last_restart_day)
        if vm_size_gib is not None and vm_size_gib >= self.vm_limit_gib:
            return CircuitBreakerDecision(
                should_restart=True,
                reason=f"VMSIZE_LIMIT_EXCEEDED ({vm_size_gib:.2f} GiB >= {self.vm_limit_gib:.2f} GiB)",
                vm_size_gib=vm_size_gib,
                days_since_restart=days_elapsed,
            )
        if days_elapsed >= self.max_days_per_process:
            return CircuitBreakerDecision(
                should_restart=True,
                reason=f"PERIODIC_DAY_LIMIT ({days_elapsed} days >= {self.max_days_per_process})",
                vm_size_gib=vm_size_gib,
                days_since_restart=days_elapsed,
            )
        return CircuitBreakerDecision(
            should_restart=False,
            reason="OK",
            vm_size_gib=vm_size_gib,
            days_since_restart=days_elapsed,
        )
