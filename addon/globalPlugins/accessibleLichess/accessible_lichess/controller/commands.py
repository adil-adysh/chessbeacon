"""Compatibility exports for application board-command contracts."""

from ..application.commands import (
	BoardCommand,
	CommandExecution,
	CommandResult,
	execute_board_command,
	parse_board_command,
)

__all__ = [
	"BoardCommand",
	"CommandExecution",
	"CommandResult",
	"execute_board_command",
	"parse_board_command",
]
