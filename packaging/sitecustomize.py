"""In the installed app's Python: use the app folder that current.txt names."""
import sys
from pathlib import Path

try:
    _root = Path(sys.prefix).parent
    sys.path.insert(0, str(_root / (_root / "current.txt").read_text(encoding="ascii").split()[1]))
except (OSError, IndexError):
    pass
