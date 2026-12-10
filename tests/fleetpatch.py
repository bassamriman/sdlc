"""Patch a fleet function everywhere it is bound: fleet.py and the fleet_* modules each import the names they call."""
from __future__ import annotations

import contextlib
import sys
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import fleet  # noqa: E402,F401  (loads every fleet_* module)

MODULES = [m for name, m in sorted(sys.modules.items()) if name == "fleet" or name.startswith("fleet_")]


@contextlib.contextmanager
def patch(name: str, *args, **kwargs):
    shared = args[0] if args else unittest.mock.MagicMock(**kwargs)
    with contextlib.ExitStack() as stack:
        for module in MODULES:
            if hasattr(module, name):
                stack.enter_context(unittest.mock.patch.object(module, name, shared))
        yield shared
