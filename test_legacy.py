"""Keep python -m unittest discover working for the original bench suite."""

from pathlib import Path
from unittest import TestLoader


def load_tests(loader, tests, pattern):
    return TestLoader().discover(
        str(Path(__file__).parent / "tests" / "legacy"), pattern or "test*.py"
    )
