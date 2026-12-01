from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
import time
from typing import Callable, Iterable, Optional, TypeVar

from . import process
from .discovery import discover_recent, refresh_last_used
from .runner_registry import get_registry
from .storage import SessionDocument, load_document


# These limits are intentionally fixed so reports are comparable between runs.
_LIMIT_LOAD_DOCUMENT = 0.25
_LIMIT_RUNNER_DISCOVERY = 0.50
_LIMIT_GLOBAL_DISCOVERY = 1.00
_LIMIT_PROCESS_REFRESH = 0.25
_LIMIT_LAST_USED_REFRESH = 1.00

T = TypeVar("T")


@dataclass(frozen=True)
class _Measurement:
    label: str
    elapsed: float
    limit: float
    detail: str

    def render(self) -> str:
        line = f"{self.label}: {self.elapsed:.3f}s (limit {self.limit:.3f}s)"
        if self.elapsed > self.limit:
            line += " NOTICE: limit breached"
        if self.detail:
            line += f"; {self.detail}"
        return line


def _measure(
    label: str,
    limit: float,
    operation: Callable[[], T],
    describe: Callable[[T], str],
) -> tuple[_Measurement, Optional[T]]:
    started = time.perf_counter()
    value: Optional[T] = None
    try:
        value = operation()
        detail = describe(value)
    except Exception as exc:
        detail = f"error: {type(exc).__name__}: {exc}"
    elapsed = time.perf_counter() - started
    return _Measurement(label, elapsed, limit, detail), value


def _count_detail(value: Iterable[object]) -> str:
    return f"sessions={len(tuple(value))}"


def run_perftest(session_file: Path, harnesses: tuple[str, ...]) -> str:
    """Run synchronous startup/discovery measurements and return a text report."""
    measurements: list[_Measurement] = []

    load_result, loaded_document = _measure(
        "load session document",
        _LIMIT_LOAD_DOCUMENT,
        lambda: load_document(session_file),
        lambda document: f"entries={len(document.entries)}",
    )
    measurements.append(load_result)

    registry = get_registry()
    for name in harnesses:
        runner = registry.get(name)
        if runner is None:
            continue
        result, _ = _measure(
            f"{name} discovery",
            _LIMIT_RUNNER_DISCOVERY,
            runner.discover,
            _count_detail,
        )
        measurements.append(result)

    global_result, discovered = _measure(
        "global discovery",
        _LIMIT_GLOBAL_DISCOVERY,
        lambda: discover_recent("all", runners=harnesses),
        _count_detail,
    )
    measurements.append(global_result)
    if discovered is None:
        discovered = []

    repeated_result, _ = _measure(
        "global discovery (repeat)",
        _LIMIT_GLOBAL_DISCOVERY,
        lambda: discover_recent("all", runners=harnesses),
        _count_detail,
    )
    measurements.append(repeated_result)

    active_result, _ = _measure(
        "active-session refresh",
        _LIMIT_PROCESS_REFRESH,
        lambda: process.refresh_active(discovered),
        lambda _: f"active={sum(entry.active for entry in discovered)}",
    )
    measurements.append(active_result)

    document = loaded_document
    if document is None:
        document = SessionDocument(session_file, [], True)
    last_used_result, _ = _measure(
        "last-used refresh",
        _LIMIT_LAST_USED_REFRESH,
        lambda: refresh_last_used(document.entries),
        lambda _: f"entries={len(document.entries)}",
    )
    measurements.append(last_used_result)

    lines = [
        "Aisema performance test",
        f"session file: {session_file}",
        f"available harnesses: {', '.join(harnesses) if harnesses else '(none)'}",
    ]
    lines.extend(measurement.render() for measurement in measurements)
    return "\n".join(lines) + "\n"
