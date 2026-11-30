from __future__ import annotations

from logging import Logger, getLogger

from ..accessible_lichess.application.diagnostics import DiagnosticEvent


class LoggingDiagnosticSink:
	"""Write only the approved structured fields from application diagnostic events."""

	def __init__(self, logger: Logger | None = None) -> None:
		self._logger = logger or getLogger("chessbeacon.application")

	def record(self, event: DiagnosticEvent) -> None:
		self._logger.info(
			"chessbeacon_event kind=%s event_id=%s correlation_id=%s operation=%s outcome=%s reason_code=%s",
			event.kind.value,
			event.event_id,
			event.correlation_id or "",
			event.operation or "",
			event.outcome or "",
			event.reason_code or "",
		)
