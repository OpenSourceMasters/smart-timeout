from __future__ import annotations

import atexit
import json
import logging
import math
import os
import tempfile
import threading
import time
import weakref
from collections import OrderedDict, deque
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any, NamedTuple

log = logging.getLogger("smart_timeout")

_FILE_FORMAT = 1
_BACKOFF_FACTOR = 2.0  # applied after a timeout
_DECAY_FACTOR = 0.9  # applied after a success, until back to 1


class Stats(NamedTuple):
    """What is currently known about one key."""

    timeout: float
    samples: int
    backoff: float


class _Entry:
    __slots__ = ("backoff", "samples", "updated")

    def __init__(self, window: int) -> None:
        self.samples: deque[float] = deque(maxlen=window)
        self.backoff = 1.0
        self.updated = time.time()


class SmartTimeout:
    """Suggests a timeout, in seconds, for each kind of call you make.

    Until ``min_samples`` calls have succeeded for a key, ``default`` is used.
    After that the timeout is the ``quantile`` of the last ``window``
    durations, multiplied by ``safety``. Each timeout doubles it, and
    successes gradually bring it back. It always stays between ``floor``
    and ``ceiling``.

    ``timeout_errors`` lists exceptions that always count as a timeout. Any
    other ``Exception`` counts only if the call had used up its timeout, so
    most libraries work without setting this.

    With ``path``, durations are loaded from that JSON file at startup and
    saved at normal interpreter exit. Keys unused for ``max_age`` seconds are
    not loaded. Only the ``max_keys`` most recently updated keys are kept.

    Instances are thread-safe.
    """

    def __init__(
        self,
        default: float = 10.0,
        floor: float = 0.5,
        ceiling: float = 60.0,
        *,
        quantile: float = 0.99,
        safety: float = 2.0,
        window: int = 200,
        min_samples: int = 20,
        timeout_errors: tuple[type[Exception], ...] = (TimeoutError,),
        path: str | os.PathLike[str] | None = None,
        max_age: float = 7 * 24 * 3600,
        max_keys: int = 1000,
    ) -> None:
        if not 0 < floor <= default <= ceiling < math.inf:
            raise ValueError("need 0 < floor <= default <= ceiling < infinity")
        if not 0 < quantile <= 1:
            raise ValueError("quantile must be above 0 and at most 1")
        if not 1 <= safety < math.inf:
            raise ValueError("safety must be at least 1")
        if not 1 <= min_samples <= window:
            raise ValueError("need 1 <= min_samples <= window")
        if not max_age > 0:
            raise ValueError("max_age must be above 0")
        if max_keys < 1:
            raise ValueError("max_keys must be at least 1")

        self.default = float(default)
        self.floor = float(floor)
        self.ceiling = float(ceiling)
        self.quantile = quantile
        self.safety = safety
        self.window = window
        self.min_samples = min_samples
        self.timeout_errors = timeout_errors
        self.path = os.fspath(path) if path is not None else None
        self.max_age = max_age
        self.max_keys = max_keys
        self._entries: OrderedDict[str, _Entry] = OrderedDict()
        self._lock = threading.Lock()

        if self.path is not None:
            self._load(self.path)
            _save_at_exit.add(self)

    def get(self, key: str) -> float:
        """Return the timeout to use now for ``key``."""
        with self._lock:
            return self._timeout(self._entries.get(key))

    @contextmanager
    def call(self, key: str) -> Iterator[float]:
        """Time one call: yields the timeout to use and learns from the result.

        Put a single attempt inside the block. Exceptions are never swallowed.
        """
        timeout = self.get(key)
        start = time.monotonic()
        try:
            yield timeout
        except Exception as exc:
            elapsed = time.monotonic() - start
            if isinstance(exc, self.timeout_errors) or elapsed >= timeout:
                self.record_timeout(key, timeout)
            raise
        self.record(key, time.monotonic() - start)

    def record(self, key: str, seconds: float) -> None:
        """Record a successful call, for when ``call()`` doesn't fit."""
        if not 0 <= seconds < math.inf:
            raise ValueError("seconds must be finite and not negative")
        with self._lock:
            entry = self._touch(key)
            entry.samples.append(float(seconds))
            entry.backoff = max(entry.backoff * _DECAY_FACTOR, 1.0)

    def record_timeout(self, key: str, timeout: float | None = None) -> None:
        """Record a call that timed out, so the next one gets longer.

        Pass the ``timeout`` that call used. Many calls failing together then
        lengthen the timeout once, not once each.
        """
        with self._lock:
            entry = self._touch(key)
            current = self._timeout(entry)
            if current >= self.ceiling:
                return
            if timeout is not None and current > timeout:
                return  # already lengthened since that call began
            entry.backoff *= _BACKOFF_FACTOR

    def stats(self, key: str) -> Stats:
        """Return the current timeout, sample count and backoff for ``key``."""
        with self._lock:
            entry = self._entries.get(key)
            if entry is None:
                return Stats(self.default, 0, 1.0)
            return Stats(self._timeout(entry), len(entry.samples), entry.backoff)

    def forget(self, key: str | None = None) -> None:
        """Forget one key, or everything when no key is given."""
        with self._lock:
            if key is None:
                self._entries.clear()
            else:
                self._entries.pop(key, None)

    def save(self) -> None:
        """Write what was learned to ``path``, replacing the file atomically."""
        if self.path is None:
            raise ValueError("SmartTimeout was created without a path")
        with self._lock:
            keys = {
                key: {"updated": entry.updated, "samples": list(entry.samples)}
                for key, entry in self._entries.items()
                if entry.samples
            }
        folder = os.path.dirname(os.path.abspath(self.path))
        os.makedirs(folder, exist_ok=True)
        fd, temporary = tempfile.mkstemp(prefix=".smart-timeout-", dir=folder)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                json.dump({"format": _FILE_FORMAT, "keys": keys}, file)
            os.replace(temporary, self.path)
        except BaseException:
            os.unlink(temporary)
            raise

    def _timeout(self, entry: _Entry | None) -> float:
        if entry is None:
            return self.default
        if len(entry.samples) < self.min_samples:
            base = self.default
        else:
            ordered = sorted(entry.samples)
            rank = math.ceil(self.quantile * len(ordered)) - 1
            base = max(ordered[rank] * self.safety, self.floor)
        return min(base * entry.backoff, self.ceiling)

    def _touch(self, key: str) -> _Entry:
        if not isinstance(key, str):
            raise TypeError("key must be a string")
        entry = self._entries.get(key)
        if entry is None:
            entry = self._entries[key] = _Entry(self.window)
            if len(self._entries) > self.max_keys:
                self._entries.popitem(last=False)
        else:
            self._entries.move_to_end(key)
            entry.updated = time.time()
        return entry

    def _load(self, path: str) -> None:
        try:
            with open(path, encoding="utf-8") as file:
                entries = self._parse(json.load(file))
        except FileNotFoundError:
            return
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as exc:
            # A cache of timings is never worth stopping the application for.
            log.warning("Starting fresh, could not load %s: %r", path, exc)
            return
        entries.sort(key=lambda item: item[1].updated)
        self._entries.update(entries[-self.max_keys :])

    def _parse(self, data: Any) -> list[tuple[str, _Entry]]:
        if data["format"] != _FILE_FORMAT:
            raise ValueError(f"unknown file format {data['format']!r}")
        now = time.time()
        entries = []
        for key, saved in data["keys"].items():
            entry = _Entry(self.window)
            entry.updated = min(float(saved["updated"]), now)
            samples = [float(value) for value in saved["samples"]]
            if not all(0 <= value < math.inf for value in samples):
                raise ValueError(f"bad duration for {key!r}")
            entry.samples.extend(samples)
            if now - entry.updated <= self.max_age:
                entries.append((key, entry))
        return entries


_save_at_exit: weakref.WeakSet[SmartTimeout] = weakref.WeakSet()


@atexit.register
def _save_all() -> None:
    for smart in list(_save_at_exit):
        try:
            smart.save()
        except OSError as exc:
            log.warning("Could not save %s: %r", smart.path, exc)
