from site_scons.site_tools.NVDATool.typings import AddonInfo, BrailleTables, SymbolDictionaries
from site_scons.site_tools.NVDATool.utils import _

addon_info = AddonInfo(
	addon_name="accessibleLichess",
	addon_summary=_("ChessBeacon"),
	addon_description=_("Accessible offline chess for NVDA: local human and engine games, clocks, PGN save/resume/review, local engine analysis, ranked exploration, and position inspection."),
	addon_version="0.1.0",
	addon_changelog=_("Offline chess gameplay: local games, clocks, engine opponent, PGN save/resume/review, and accessible controls."),
	addon_author="Adilh",
	addon_url="https://github.com/adil-adysh/chessbeacon",
	addon_sourceURL="https://github.com/adil-adysh/chessbeacon",
	addon_docFileName="readme.html",
	addon_minimumNVDAVersion="2024.1",
	addon_lastTestedNVDAVersion="2026.3.1",
	addon_updateChannel=None,
	addon_license="GPL v3 or later",
	addon_licenseURL="https://www.gnu.org/licenses/gpl-3.0.html",
)

pythonSources: list[str] = ["addon/globalPlugins/**/*.py"]
i18nSources: list[str] = pythonSources + ["buildVars.py"]
excludedFiles: list[str] = ["**/__pycache__/**", "**/*.pyc"]
baseLanguage: str = "en"
markdownExtensions: list[str] = ["markdown.extensions.tables"]
brailleTables: BrailleTables = {}
symbolDictionaries: SymbolDictionaries = {}
