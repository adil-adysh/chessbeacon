"""Shared test bootstrap.

Importing the NVDA global-plugin package puts the bundled ``chess`` package on
``sys.path`` before any test module imports it, so a single test file can be run
in isolation instead of relying on another module having imported it first.
"""

import globalPlugins.accessibleLichess  # noqa: F401
