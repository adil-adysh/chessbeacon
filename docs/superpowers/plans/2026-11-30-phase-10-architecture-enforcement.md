# Phase 10 Architecture Enforcement Plan

**Goal:** Make dependency direction, ownership-sensitive UI behavior, vendor preservation and package identity reviewable by automated checks in local runs and CI.

**Approach:** Use a small AST checker with focused unit tests rather than introducing a new architecture-analysis framework. Run Pyright over the application package, where the current contracts live.

## Constraints

- Do not rearrange modules or introduce new runtime dependencies.
- Keep the checker limited to enforceable source rules; it is not proof of runtime threading or accessibility behavior.
- Compare pull-request changes against the base revision to catch committed edits to vendored python-chess.
- Preserve `accessibleLichess`, `accessible_lichess` and the manifest template.

## Tasks

- [x] Add tests for domain/application/policy/UI/engine/infrastructure boundaries, other runtime packages, import cycles, vendor paths and add-on identity.
- [x] Add `scripts/check_architecture.py` with import resolution for absolute and relative imports, UI mutation checks, internal-cycle detection and vendor/base comparison.
- [x] Run the architecture checker in the Windows CI workflow.
- [x] Add Pyright to development tools and run it over `accessible_lichess/application`.
- [x] Fix application contract typing issues exposed by Pyright without changing ownership or accepted workflows.
- [x] Record final full-suite, lint, type, package and diff-check results after documentation is updated.

## Verification record

- `python -m pytest tests/unit/test_architecture_boundaries.py -q`: **11 passed**.
- `python -m pytest`: **696 passed**.
- `python -m ruff check addon/globalPlugins/accessibleLichess tests scripts`: passed.
- `python -m pyright addon/globalPlugins/accessibleLichess/accessible_lichess/application`: **0 errors, 0 warnings**.
- `python scripts/check_architecture.py --base-ref origin/main`: passed.
- In-memory compile: **80 non-vendor Python files** passed.
- `scons` and `python scripts/validate_addon_package.py`: passed; archive inspection confirmed diagnostics and extracted UI modules.
- `git diff --check`: passed with expected LF-to-CRLF working-copy notices after documentation updates.
- NVDA runtime checks and real-account/Windows Credential Manager acceptance remain outstanding.

## Known limits

The AST checks catch direct imports and straightforward assignments/mutator calls. They cannot prove behavior hidden behind aliases, reflection, dynamic imports or arbitrary callback bodies. Manual NVDA checks remain necessary for focus, speech, keyboard routing and worker-to-UI scheduling.
