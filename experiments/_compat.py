"""Keep historical script and import paths working during the transition."""

import runpy
import sys
from importlib import import_module


def forward(name, target):
    if name == "__main__":
        runpy.run_module(target, run_name="__main__")
    else:
        sys.modules[name] = import_module(target)
