"""Shared pytest fixtures."""

import sys
import types

import pytest


def _is_patchpal(name: str) -> bool:
    return name.startswith("patchpal") and (len(name) == 8 or name[8] == ".")


def _snapshot() -> dict:
    return {name: mod for name, mod in sys.modules.items() if _is_patchpal(name)}


def _repair_patchpal_modules() -> None:
    """Make cached ``patchpal`` modules consistent with their parent packages.

    - Drop submodules whose parent package is no longer cached, so the next import
      rebuilds the package and its submodules together.
    - Re-attach submodules missing from (or replaced on) their parent package.
    """
    for name in sorted((n for n in sys.modules if _is_patchpal(n)), key=len):  # parents first
        parent_name = name.rpartition(".")[0]
        if parent_name and sys.modules.get(parent_name) is None:
            sys.modules.pop(name, None)

    for name, mod in list(sys.modules.items()):
        if not _is_patchpal(name) or mod is None:
            continue
        parent_name, _, child = name.rpartition(".")
        parent = sys.modules.get(parent_name) if parent_name else None
        if parent is None:
            continue
        current = getattr(parent, child, None)
        # Only fix module attributes; never overwrite a non-module re-export of the same name
        if current is not mod and (current is None or isinstance(current, types.ModuleType)):
            setattr(parent, child, mod)


@pytest.fixture(autouse=True)
def _restore_patchpal_modules():
    """Undo changes a test makes to cached ``patchpal`` modules.

    Some tests delete ``patchpal.*`` entries from ``sys.modules`` to force a fresh import.
    Deleting only a package (e.g. ``patchpal.agent``) leaves its submodules cached, and the
    re-imported package then lacks them as attributes, so string patch targets like
    ``"patchpal.agent.function_calling.litellm.completion"`` fail in later tests depending on
    test order. Restoring the cache after each test keeps tests independent.
    """
    saved = _snapshot()
    yield
    current = _snapshot()
    if current == saved:
        return  # nothing imported, removed or replaced (the common case)
    if any(current.get(name) is not mod for name, mod in saved.items()):
        # The test removed or replaced cached modules: put the originals back and drop
        # modules imported during the test (they may be bound to the fresh copies).
        for name in [name for name in sys.modules if _is_patchpal(name)]:
            if name not in saved:
                del sys.modules[name]
        sys.modules.update(saved)
    _repair_patchpal_modules()
