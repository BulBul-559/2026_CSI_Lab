"""Compatibility entry. Prefer python -m tools.release.pack_release."""

import sys
from pathlib import Path

if not __package__:
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tools.release import pack_release as implementation

if __name__ == "__main__":
    implementation.main()
else:
    sys.modules[__name__] = implementation
