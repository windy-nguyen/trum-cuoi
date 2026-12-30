"""Libraries that are loaded when something needs them: most of the time only a few steps are used, and the window comes up sooner."""

from __future__ import annotations

import importlib
import os
import sys
import threading
from typing import Any

_ONE_THREAD = "OPENBLAS_NUM_THREADS"
_lock = threading.Lock()


def load(name: str) -> Any:
    with _lock:
        if name in sys.modules:
            return sys.modules[name]
        os.environ[_ONE_THREAD] = "1"  # else numpy sets 350 MB aside for calculations that this app never makes
        try:
            return importlib.import_module(name)
        finally:
            del os.environ[_ONE_THREAD]  # the programs that the app starts may need them


class Later:
    def __init__(self, name: str) -> None:
        self._name = name
        self._module: Any = None

    def __getattr__(self, what: str) -> Any:
        if self._module is None:
            self._module = load(self._name)
        return getattr(self._module, what)
