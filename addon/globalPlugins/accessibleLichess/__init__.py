from pathlib import Path
import sys

_vendor_path = str(Path(__file__).resolve().parent / "vendor")
if _vendor_path not in sys.path:
	sys.path.insert(0, _vendor_path)

def __getattr__(name: str):
	if name == "GlobalPlugin":
		from .nvda_integration import GlobalPlugin

		return GlobalPlugin
	raise AttributeError(name)


__all__ = ["GlobalPlugin"]
