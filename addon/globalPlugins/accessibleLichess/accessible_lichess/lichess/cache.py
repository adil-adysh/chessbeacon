from __future__ import annotations

import math
import threading
from collections import OrderedDict
from dataclasses import dataclass
from time import monotonic
from typing import Generic, TypeVar

_Value = TypeVar("_Value")
CacheKey = tuple[str, ...]


@dataclass(frozen=True)
class CacheEntry(Generic[_Value]):
	value: _Value
	fetched_at: float
	expires_at: float
	is_fresh: bool


class LichessDataCache:
	"""Small bounded in-memory cache for display/query data, never policy authority."""

	def __init__(self, capacity: int = 64, clock=monotonic):
		if not isinstance(capacity, int) or isinstance(capacity, bool) or capacity < 1:
			raise ValueError("capacity must be a positive integer")
		self._capacity = capacity
		self._clock = clock
		self._lock = threading.Lock()
		self._entries: OrderedDict[CacheKey, tuple[object, float, float]] = OrderedDict()
		self._refresh_generations: OrderedDict[CacheKey, int] = OrderedDict()
		self._next_refresh_generation = 0
		self._hits = 0
		self._misses = 0
		self._stale_hits = 0

	def get(self, key: CacheKey) -> CacheEntry | None:
		self._validate_key(key)
		now = self._clock()
		with self._lock:
			entry = self._entries.get(key)
			if entry is None:
				self._misses += 1
				return None
			value, fetched_at, expires_at = entry
			self._entries.move_to_end(key)
			is_fresh = now < expires_at
			if is_fresh:
				self._hits += 1
			else:
				self._stale_hits += 1
			return CacheEntry(value, fetched_at, expires_at, is_fresh)

	def stats(self) -> tuple[int, int, int]:
		"""Return (fresh_hits, misses, stale_hits) recorded by this memory cache."""
		with self._lock:
			return (self._hits, self._misses, self._stale_hits)

	def clear(self) -> None:
		with self._lock:
			self._entries.clear()
			self._refresh_generations.clear()
			self._next_refresh_generation += 1

	def get_fresh(self, key: CacheKey) -> CacheEntry | None:
		entry = self.get(key)
		return entry if entry is not None and entry.is_fresh else None

	def put(self, key: CacheKey, value: _Value, ttl_seconds: float) -> None:
		self._validate_key(key)
		ttl = self._validated_ttl(ttl_seconds)
		with self._lock:
			self._next_refresh_generation += 1
			self._refresh_generations[key] = self._next_refresh_generation
			self._refresh_generations.move_to_end(key)
			self._trim_refresh_generations()
			self._store_locked(key, value, ttl)

	def begin_refresh(self, key: CacheKey) -> int:
		"""Return a token that only the latest refresh for this key may commit."""
		self._validate_key(key)
		with self._lock:
			self._next_refresh_generation += 1
			generation = self._next_refresh_generation
			self._refresh_generations[key] = generation
			self._refresh_generations.move_to_end(key)
			self._trim_refresh_generations()
			return generation

	def put_if_current(self, key: CacheKey, generation: int, value: _Value, ttl_seconds: float) -> bool:
		"""Commit a refresh result only if no newer refresh or direct put superseded it."""
		self._validate_key(key)
		ttl = self._validated_ttl(ttl_seconds)
		with self._lock:
			if self._refresh_generations.get(key) != generation:
				return False
			self._refresh_generations.move_to_end(key)
			self._store_locked(key, value, ttl)
			return True

	def invalidate(self, key: CacheKey) -> None:
		self._validate_key(key)
		with self._lock:
			self._entries.pop(key, None)
			self._refresh_generations.pop(key, None)

	def invalidate_prefix(self, prefix: CacheKey) -> None:
		self._validate_key(prefix)
		with self._lock:
			for key in tuple(self._entries):
				if key[: len(prefix)] == prefix:
					del self._entries[key]
			for key in tuple(self._refresh_generations):
				if key[: len(prefix)] == prefix:
					del self._refresh_generations[key]

	def _store_locked(self, key: CacheKey, value: object, ttl: float) -> None:
		fetched_at = self._clock()
		self._entries[key] = (value, fetched_at, fetched_at + ttl)
		self._entries.move_to_end(key)
		while len(self._entries) > self._capacity:
			self._entries.popitem(last=False)

	def _trim_refresh_generations(self) -> None:
		while len(self._refresh_generations) > self._capacity:
			self._refresh_generations.popitem(last=False)

	@staticmethod
	def _validated_ttl(ttl_seconds: float) -> float:
		if not isinstance(ttl_seconds, (int, float)) or isinstance(ttl_seconds, bool):
			raise TypeError("ttl must be a number")
		ttl = float(ttl_seconds)
		if not math.isfinite(ttl) or ttl <= 0:
			raise ValueError("ttl must be a finite positive number")
		return ttl

	@staticmethod
	def _validate_key(key: CacheKey) -> None:
		if not isinstance(key, tuple) or not key or any(not isinstance(part, str) or not part for part in key):
			raise ValueError("cache key must be a non-empty tuple of non-empty strings")
