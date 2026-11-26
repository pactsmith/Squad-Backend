"""Safe module loader for directories whose spec names match Python stdlib ('io/', 'logging/').

Python reserves 'io' (built-in) and 'logging' (stdlib). Loading Agent_WorkFlow/io/*.py
and Agent_WorkFlow/logging/shadow_log.py via spec_from_file_location under dedicated
'squad_io.*' and 'squad_logging.*' namespaces preserves the exact spec folder layout
without shadowing Python's standard library.
"""

from __future__ import annotations

import importlib.util
import sys
from pathlib import Path
from types import ModuleType

ROOT_DIR = Path(__file__).resolve().parent


def load_submodule(folder: str, module_name: str, namespace: str) -> ModuleType:
    """Load `<ROOT_DIR>/<folder>/<module_name>.py` under `<namespace>.<module_name>`."""
    full_name = f"{namespace}.{module_name}"
    if full_name in sys.modules:
        return sys.modules[full_name]

    file_path = ROOT_DIR / folder / f"{module_name}.py"
    if not file_path.is_file():
        raise FileNotFoundError(f"Module file not found: {file_path}")

    spec = importlib.util.spec_from_file_location(full_name, file_path)
    if spec is None or spec.loader is None:
        raise ImportError(f"Cannot build module spec for {file_path}")

    mod = importlib.util.module_from_spec(spec)
    sys.modules[full_name] = mod
    spec.loader.exec_module(mod)
    return mod


def load_io(module_name: str) -> ModuleType:
    return load_submodule("io", module_name, "squad_io")


def load_logging(module_name: str = "shadow_log") -> ModuleType:
    return load_submodule("logging", module_name, "squad_logging")
