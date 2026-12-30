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
        os.environ[_ONE_THREAD] = "1"
        try:
            return importlib.import_module(name)
        finally:
            del os.environ[_ONE_THREAD]


class Later:
    def __init__(self, name: str) -> None:
        self._name = name
        self._module: Any = None

    def __getattr__(self, what: str) -> Any:
        if self._module is None:
            self._module = load(self._name)
        return getattr(self._module, what)
