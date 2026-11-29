# Architecture

The code is organized under `addon/globalPlugins` so SCons places every runtime module in the installable NVDA archive. `accessibleLichess` is the NVDA-facing global plugin and wx dialog. Its nested `accessible_lichess` package contains independent chess, controller, policy, presentation and network modules. The `vendor/chess` directory bundles python-chess; the plugin adds this directory to Python's import path before loading the core.

The chess core owns board state, legal moves, FEN, PGN review and square queries. The controller owns the selected square, orientation, current application mode and fair-play context. Presentation converts structured board and move information into text. The NVDA dialog forwards user commands to the controller and exposes 64 labeled squares in a wx list box, plus a read-only position text control, for keyboard and screen-reader access. The Lichess client is synchronous by design and must be called from a worker, never from an NVDA event handler.

Modes are enumerated for offline board, PGN review, live broadcast, online game, analysis and puzzle. M0 activates only offline board and PGN review. Capability checks deny engine recommendations, AI move suggestions and external evaluations during active competitive games. Gameplay and evaluation services are not implemented, so the policy boundary is not a compliance claim.

Tests run under regular Python and do not import NVDA or wx. NVDA-specific integration requires runtime testing with the declared NVDA versions. Chessmart is an existing NVDA chess add-on with broad board, engine and variant features; this M0 builds a separate controller/client foundation and intentionally does not duplicate those features. See [Chessmart](https://github.com/blindpandas/chessmart).
