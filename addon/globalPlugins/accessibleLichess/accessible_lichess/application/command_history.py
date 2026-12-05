"""Bounded session history for a board command field."""

from collections import deque


class CommandHistory:
	def __init__(self) -> None:
		self._entries: deque[str] = deque(maxlen=40)
		self._index: int | None = None
		self._draft = ""

	def reset_navigation(self) -> None:
		self._index = None
		self._draft = ""

	def remember(self, text: str) -> None:
		text = text.strip()
		if text and len(text) <= 256 and (not self._entries or self._entries[-1] != text):
			self._entries.append(text)
		self.reset_navigation()

	def recall(self, text: str, *, previous: bool) -> str:
		if not self._entries:
			return text
		if self._index is None:
			if not previous:
				return text
			self._draft = text
			self._index = len(self._entries) - 1
		elif previous:
			self._index = max(0, self._index - 1)
		elif self._index + 1 == len(self._entries):
			draft = self._draft
			self.reset_navigation()
			return draft
		else:
			self._index += 1
		return self._entries[self._index]
