"""The scripts of tools/ import modules of Spola that exist. No CI runs
them, so an import left behind by a move (spola.file_managers, which the
layers made spola.app.file_managers) broke three of them in silence: two
went on without installing the file manager integration. Read without
importing anything: the names are looked for in the modules' source."""

import ast
import re
import unittest
from pathlib import Path

import _setup

TOOLS = _setup.ROOT / "tools"
SRC = _setup.ROOT / "src"
FROM = re.compile(r"\bfrom\s+(spola(?:\.\w+)*)\s+import\s+([\w\s,]+?)(?=;|\"|'|\\|\)|$)", re.MULTILINE)
IMPORT = re.compile(r"\bimport\s+(spola(?:\.\w+)+)")


def source_of(module: str) -> Path | None:
    """The file of a module of src/ ("spola.app.config"), or None."""
    base = SRC.joinpath(*module.split("."))
    for path in (base.with_suffix(".py"), base / "__init__.py"):
        if path.is_file():
            return path
    return None


def names_of(module: str) -> set[str]:
    """The names a module defines at its top level (in ifs and trys too)."""
    tree = ast.parse(source_of(module).read_text(encoding="utf-8"))
    found: set[str] = set()
    todo = list(tree.body)
    while todo:
        node = todo.pop()
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            found.add(node.name)
        elif isinstance(node, (ast.Assign, ast.AnnAssign)):
            targets = node.targets if isinstance(node, ast.Assign) else [node.target]
            found.update(n.id for t in targets for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(node, (ast.Import, ast.ImportFrom)):
            found.update((a.asname or a.name).split(".")[0] for a in node.names)
        elif isinstance(node, (ast.If, ast.Try)):
            todo += node.body + node.orelse + getattr(node, "finalbody", [])
            todo += [n for handler in getattr(node, "handlers", []) for n in handler.body]
    return found


def missing(text: str) -> list[str]:
    """The imports of Spola written in that text that do not exist."""
    wrong = []
    for module in IMPORT.findall(text):
        if source_of(module) is None:
            wrong.append(f"import {module}")
    for module, listed in FROM.findall(text):
        if source_of(module) is None:
            wrong.append(f"from {module}")
            continue
        for name in (part.split()[0] for part in listed.split(",") if part.strip()):
            if source_of(f"{module}.{name}") is None and name not in names_of(module):
                wrong.append(f"from {module} import {name}")
    return wrong


class ToolsImportsTest(unittest.TestCase):
    def test_every_import_of_spola_in_tools_exists(self):
        scripts = sorted(p for p in TOOLS.iterdir() if p.suffix in (".sh", ".py"))
        self.assertTrue(scripts)
        for script in scripts:
            with self.subTest(script.name):
                self.assertEqual(missing(script.read_text(encoding="utf-8")), [])

    def test_a_module_that_moved_is_found_out(self):
        # the three scripts as they were before 0.3.53, in their own quoting
        self.assertEqual(missing('python3 -c "import sys; from spola import file_managers as n; n.install()"'),
                         ["from spola import file_managers"])
        self.assertEqual(missing("from spola.app import config, versions; from spola.app.services import nothing"),
                         ["from spola.app.services import nothing"])
        self.assertEqual(missing("import spola.gone"), ["import spola.gone"])
        self.assertEqual(missing("from spola.app import file_managers as n"), [])


if __name__ == "__main__":
    unittest.main()
