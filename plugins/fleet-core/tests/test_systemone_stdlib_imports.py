"""The System One modules import nothing outside the standard library (issues #382, #438).

The plugin test job installs pydantic, pyyaml, requests and jsonschema, so an
accidental import of one of them would pass every other test. This guard parses
each module and allows only ``sys.stdlib_module_names`` and ``__future__``.
Sibling modules are loaded through ``_load_sibling``, never through an import
statement, so they need no allowance here.
"""

from __future__ import annotations

import ast
import sys
from pathlib import Path

import pytest

FLEET_COMMONS = Path(__file__).resolve().parents[1] / "scripts" / "fleet_commons"
GUARDED = (
    "systemone_client.py", "visual_verdict_log.py", "decision_router.py", "decision_eval.py",
)


def _imported_roots(source: str) -> set[str]:
    roots: set[str] = set()
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            roots.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            if node.level:
                roots.add(f".{node.module or ''}")  # a relative import is not allowed either
            elif node.module:
                roots.add(node.module.split(".")[0])
    return roots


def _offenders(source: str) -> set[str]:
    allowed = set(sys.stdlib_module_names) | {"__future__"}
    return {root for root in _imported_roots(source) if root not in allowed}


@pytest.mark.parametrize("name", GUARDED)
def test_module_imports_only_the_standard_library(name: str) -> None:
    source = (FLEET_COMMONS / name).read_text(encoding="utf-8")
    assert _offenders(source) == set()


def test_guard_catches_third_party_and_nested_imports() -> None:
    source = "import json\nfrom requests import get\ndef f():\n    import pydantic\n"
    assert _offenders(source) == {"requests", "pydantic"}
    assert _offenders("from . import jev_log\n") == {"."}
