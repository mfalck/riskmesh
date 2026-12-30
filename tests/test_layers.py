"""
domain/ holds the mathematics and the data model, and knows nothing of who uses them: how a figure or a conclusion
is used is decided in services/. An import the other way would let a rule of the services into the calculations.
"""

import ast
from pathlib import Path

import pytest

import riskmesh

PACKAGE = Path(riskmesh.__file__).parent


def imported(source, package):
    """The full names of what the source of a module in `package` imports, also inside functions."""
    for node in ast.walk(ast.parse(source)):
        if isinstance(node, ast.Import):
            yield from (a.name for a in node.names)
        elif isinstance(node, ast.ImportFrom):
            parts = package.split(".")
            base = parts[:len(parts) - node.level + 1] if node.level else []
            yield from (".".join([*base, *([node.module] if node.module else []), a.name]) for a in node.names)


def outside(names):
    return [n for n in names if n.split(".")[0] == "riskmesh" and not n.startswith("riskmesh.domain.")]


def test_the_domain_imports_nothing_else_of_riskmesh():
    files = sorted((PACKAGE / "domain").rglob("*.py"))
    assert len(files) > 20   # an empty list would pass without checking anything
    found = {}
    for path in files:
        package = ".".join(["riskmesh", *path.parent.relative_to(PACKAGE).parts])
        wrong = outside(imported(path.read_text(encoding="utf-8"), package))
        if wrong:
            found[path.relative_to(PACKAGE).as_posix()] = wrong
    assert not found


@pytest.mark.parametrize("line", [
    "from ..services import closing", "from ..services.core import ServiceCore", "from .. import services",
    "import riskmesh.services", "from riskmesh.services.core import _now",
    "def f():\n    from ..services.core import _now"])
def test_an_import_from_the_services_is_found(line):
    assert outside(imported(line, "riskmesh.domain"))


def test_imports_within_the_domain_are_fine():
    assert not outside(imported("import math\nfrom . import audit\nfrom .errors import ValidationError\n"
                                "from ..domain import analytic", "riskmesh.domain"))
