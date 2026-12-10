"""Downloadable chess-engine providers."""

from .base import EngineProvider
from .stockfish import StockfishProvider

__all__ = ["EngineProvider", "StockfishProvider"]
