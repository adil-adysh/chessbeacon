"""Small account- and filter-scoped in-memory puzzle prefetch queue."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from threading import Lock

from .models import Puzzle


@dataclass(frozen=True)
class PuzzleQueueKey:
	account_id: str
	account_generation: int
	angle: str
	difficulty: str
	mode: str = "training"


class PuzzlePrefetchQueue:
	"""Bounded queue whose completions are fenced by key and request ticket."""

	def __init__(self, capacity: int = 3):
		if capacity < 1:
			raise ValueError("Puzzle queue capacity must be positive")
		self._capacity = capacity
		self._key: PuzzleQueueKey | None = None
		self._items: deque[Puzzle] = deque()
		self._recent_ids: deque[str] = deque()
		self._ids: set[str] = set()
		self._ticket = 0
		self._inflight = False
		self._lock = Lock()

	def take(self, key: PuzzleQueueKey) -> Puzzle | None:
		with self._lock:
			self._select_key(key)
			if not self._items:
				return None
			return self._items.popleft()

	def begin_prefetch(self, key: PuzzleQueueKey, *, low_watermark: int = 1) -> int | None:
		with self._lock:
			self._select_key(key)
			if self._inflight or len(self._items) > low_watermark:
				return None
			self._ticket += 1
			self._inflight = True
			return self._ticket

	def complete(self, key: PuzzleQueueKey, ticket: int, puzzles: tuple[Puzzle, ...]) -> bool:
		with self._lock:
			if key != self._key or ticket != self._ticket or not self._inflight:
				return False
			self._inflight = False
			for puzzle in puzzles:
				if puzzle.id in self._ids:
					continue
				self._items.append(puzzle)
				self._ids.add(puzzle.id)
				self._recent_ids.append(puzzle.id)
				if len(self._recent_ids) > 128:
					self._ids.discard(self._recent_ids.popleft())
				if len(self._items) >= self._capacity:
					break
			return True

	def fail(self, key: PuzzleQueueKey, ticket: int) -> None:
		with self._lock:
			if key == self._key and ticket == self._ticket:
				self._inflight = False

	def invalidate(self) -> None:
		with self._lock:
			self._key = None
			self._items.clear()
			self._recent_ids.clear()
			self._ids.clear()
			self._inflight = False
			self._ticket += 1

	@property
	def size(self) -> int:
		with self._lock:
			return len(self._items)

	def _select_key(self, key: PuzzleQueueKey) -> None:
		if key == self._key:
			return
		self._key = key
		self._items.clear()
		self._recent_ids.clear()
		self._ids.clear()
		self._inflight = False
		self._ticket += 1
