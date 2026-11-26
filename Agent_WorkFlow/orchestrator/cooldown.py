"""Deduplication, per-agent cooldown/rate limiting, and single-instance lock guards."""

from __future__ import annotations

import os
import time
from collections import OrderedDict, deque
from pathlib import Path
from typing import Callable


class InstanceAlreadyRunningError(RuntimeError):
    """Raised when a second agent-service instance attempts to acquire the lock."""


class SingleInstanceLock:
    """File-based exclusive lock guard preventing two local instances from double-replying."""

    _ACTIVE_IN_PROCESS: set[Path] = set()

    def __init__(self, lock_path: Path | str | None = None) -> None:
        raw = lock_path or os.getenv("LOCK_FILE_PATH", ".agent_service.lock")
        self.lock_path = Path(raw).resolve()
        self._fd: int | None = None

    def acquire(self) -> None:
        if self._fd is not None:
            return
        if self.lock_path in self._ACTIVE_IN_PROCESS:
            raise InstanceAlreadyRunningError(
                f"Another agent-service instance already holds {self.lock_path}"
            )
        self.lock_path.parent.mkdir(parents=True, exist_ok=True)
        try:
            fd = os.open(
                str(self.lock_path),
                os.O_CREAT | os.O_EXCL | os.O_RDWR,
            )
        except FileExistsError as exc:
            # Check if stale PID file from a dead external process
            if self._try_clear_stale_lock():
                return self.acquire()
            raise InstanceAlreadyRunningError(
                f"Lock file already exists: {self.lock_path}"
            ) from exc

        os.write(fd, f"{os.getpid()}\n".encode("utf-8"))
        self._fd = fd
        self._ACTIVE_IN_PROCESS.add(self.lock_path)

    def _try_clear_stale_lock(self) -> bool:
        if self.lock_path in self._ACTIVE_IN_PROCESS:
            return False
        try:
            content = self.lock_path.read_text(encoding="utf-8").strip()
            pid = int(content) if content else -1
        except (OSError, ValueError):
            return False

        if pid <= 0:
            return False
        if pid == os.getpid():
            return False

        if _is_pid_alive(pid):
            return False

        try:
            self.lock_path.unlink(missing_ok=True)
            return True
        except OSError:
            return False

    def release(self) -> None:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
            self._fd = None
        self._ACTIVE_IN_PROCESS.discard(self.lock_path)
        try:
            self.lock_path.unlink(missing_ok=True)
        except OSError:
            pass

    def __enter__(self) -> SingleInstanceLock:
        self.acquire()
        return self

    def __exit__(self, exc_type: object, exc: object, tb: object) -> None:
        self.release()


def _is_pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class BoundedDedupeCache:
    """Bounded TTL cache preventing duplicate processing of identical (squad_id, message_id)."""

    def __init__(
        self,
        *,
        max_entries: int = 10_000,
        ttl_sec: float = 3600.0,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_entries = max(1, max_entries)
        self.ttl_sec = max(1.0, ttl_sec)
        self._clock = clock or time.monotonic
        self._seen: OrderedDict[tuple[str, str], float] = OrderedDict()

    def _evict_expired(self, now: float) -> None:
        cutoff = now - self.ttl_sec
        while self._seen:
            _, ts = next(iter(self._seen.items()))
            if ts >= cutoff:
                break
            self._seen.popitem(last=False)

    def is_duplicate(self, squad_id: str, message_id: str, now: float | None = None) -> bool:
        ts = self._clock() if now is None else now
        self._evict_expired(ts)
        key = (squad_id, message_id)
        if key in self._seen:
            self._seen.move_to_end(key)
            return True
        return False

    def mark_seen(self, squad_id: str, message_id: str, now: float | None = None) -> None:
        ts = self._clock() if now is None else now
        self._evict_expired(ts)
        key = (squad_id, message_id)
        self._seen[key] = ts
        self._seen.move_to_end(key)
        while len(self._seen) > self.max_entries:
            self._seen.popitem(last=False)

    def check_and_mark(self, squad_id: str, message_id: str, now: float | None = None) -> bool:
        """Return True if already seen (duplicate); otherwise mark seen and return False."""
        ts = self._clock() if now is None else now
        if self.is_duplicate(squad_id, message_id, now=ts):
            return True
        self.mark_seen(squad_id, message_id, now=ts)
        return False

    def __len__(self) -> int:
        return len(self._seen)


class CooldownTracker:
    """Bounded per-(squad, agent) cooldown and 10-minute sliding-window rate limiter."""

    WINDOW_SEC = 600.0

    def __init__(
        self,
        *,
        max_keys: int = 2_000,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.max_keys = max(1, max_keys)
        self._clock = clock or time.monotonic
        self._history: OrderedDict[tuple[str, str], deque[float]] = OrderedDict()

    def _prune_key(self, key: tuple[str, str], now: float) -> deque[float]:
        q = self._history.get(key)
        if q is None:
            return deque()
        cutoff = now - self.WINDOW_SEC
        while q and q[0] < cutoff:
            q.popleft()
        if not q:
            self._history.pop(key, None)
        else:
            self._history.move_to_end(key)
        return q

    def can_speak(
        self,
        squad_id: str,
        agent_id: str,
        *,
        max_msgs_per_10min: int,
        cooldown_sec: float = 0.0,
        now: float | None = None,
    ) -> tuple[bool, str | None]:
        ts = self._clock() if now is None else now
        key = (squad_id, agent_id)
        q = self._prune_key(key, ts)

        if max_msgs_per_10min <= 0:
            return False, "rate_limit_zero"

        if len(q) >= max_msgs_per_10min:
            return False, f"rate_limit_10min({len(q)}/{max_msgs_per_10min})"

        if q and cooldown_sec > 0.0:
            elapsed = ts - q[-1]
            if elapsed < cooldown_sec:
                return False, f"cooldown({elapsed:.1f}s<{cooldown_sec:.1f}s)"

        return True, None

    def record_spoke(self, squad_id: str, agent_id: str, now: float | None = None) -> None:
        ts = self._clock() if now is None else now
        key = (squad_id, agent_id)
        q = self._prune_key(key, ts)
        if key not in self._history:
            self._history[key] = q
        q.append(ts)
        self._history.move_to_end(key)
        while len(self._history) > self.max_keys:
            self._history.popitem(last=False)
