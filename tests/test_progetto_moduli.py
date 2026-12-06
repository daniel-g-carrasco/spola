#!/usr/bin/env python3
"""Every module of src/spola is named in docs/progetto.md, appendix AQ, in
the row of its layer: the table a reader uses to find a file. It had
fallen behind the code (a dozen modules missing, the §3 table of the first
design read as today's); a new module now fails here until it is added
(maintenance audit of 2026-12-06, MN-17)."""

import re
import unittest

import _setup

SRC = _setup.ROOT / "src" / "spola"
DOC = _setup.ROOT / "docs" / "progetto.md"
HEADING = "## Appendice AQ."
ROWS = {"core": "| `core/` |", "data": "| `data/` |", "app": "| `app/` |", "gui": "| `gui/` |", "": "| radice |"}


def table(text: str) -> dict[str, set[str]]:
    """The names in backticks of each layer's row of appendix AQ."""
    section = text.split(HEADING, 1)[1].split("\n## ", 1)[0]
    names = {}
    for layer, start in ROWS.items():
        row = next((line for line in section.splitlines() if line.startswith(start)), None)
        if row is None:
            raise AssertionError(f"appendix AQ has no row {start!r}")
        cells = row.split("|")
        names[layer] = set(re.findall(r"`([^`/]+)`", cells[2]))     # the second cell: what the layer holds
    return names


def missing(text: str, modules: list[tuple[str, str]]) -> list[str]:
    """The modules, (layer, name), that appendix AQ does not name in their row."""
    names = table(text)
    return [f"{layer + '/' if layer else ''}{name}.py" for layer, name in modules if name not in names[layer]]


def modules() -> list[tuple[str, str]]:
    found = []
    for path in sorted(SRC.rglob("*.py")):
        rel = path.relative_to(SRC)
        layer = rel.parts[0] if len(rel.parts) > 1 else ""
        if layer and path.name == "__init__.py":
            continue                       # a layer's package marker, not a module
        found.append((layer, path.stem))
    return found


class AppendixAQTest(unittest.TestCase):
    def test_every_module_is_named_in_its_layer(self):
        self.assertEqual(missing(DOC.read_text(encoding="utf-8"), modules()), [])

    def test_the_layers_are_the_ones_on_disk(self):
        self.assertEqual({layer for layer, _ in modules()}, set(ROWS))

    def test_it_catches_a_module_left_out(self):
        doc = (f"{HEADING} X\n\n| Strato | Cosa | Importa |\n|---|---|---|\n| `core/` | `filetree` | `core` |\n"
               "| `data/` | `listings` | `data` |\n| `app/` | `engine` | `app` |\n| `gui/` | `window` | tutto |\n"
               "| radice | `cli` | |\n\n## Appendice AR. Y\n\n| `app/` | `jobs` | |\n")
        self.assertEqual(missing(doc, [("app", "engine"), ("app", "jobs"), ("gui", "engine"), ("", "cli")]),
                         ["app/jobs.py", "gui/engine.py"])

    def test_section_three_points_to_the_appendix(self):
        text = DOC.read_text(encoding="utf-8")
        section = text.split("### Moduli previsti", 1)[1].split("\n## ", 1)[0]
        self.assertIn("appendice AQ", section)


if __name__ == "__main__":
    unittest.main()
