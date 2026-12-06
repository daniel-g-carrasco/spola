#!/usr/bin/env python3
"""What a run does is said with one text, in the window's preview and on the
command line: the kinds of change of a plan and the public links the run
would remove come from app/plan_text.py, and the words are nowhere else
(two copies of them, in cli.py and window.py, were found on 2026-12-06)."""

import ast
import unittest

import _setup

from spola.app import plan_text
from spola.app.rclone import Plan

SRC = _setup.ROOT / "src" / "spola"


def literals(path) -> list[str]:
    """The string constants of a source file (texts as written, a docstring too)."""
    return [node.value for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
            if isinstance(node, ast.Constant) and isinstance(node.value, str)]


class SectionsTest(unittest.TestCase):
    def test_every_kind_once_in_the_preview_order_with_its_items(self):
        plan = Plan(upload=["a"], download=["b"], moved_remote=[("c", "d")], refused=["e"])
        found = plan_text.sections(plan)
        self.assertEqual([s.kind for s in found],
                         ["upload", "download", "moved_remote", "moved_local", "replace_local", "delete_local",
                          "delete_remote", "conflicts", "refused"])
        for section in found:
            self.assertIs(section.items, getattr(plan, section.kind))
        by_kind = {s.kind: s for s in found}
        self.assertEqual({k for k, s in by_kind.items() if s.on_koofr}, {"download", "delete_remote"})
        self.assertEqual({k for k, s in by_kind.items() if s.side == 1}, {"download", "moved_local", "delete_remote"})
        self.assertEqual({k for k, s in by_kind.items() if s.moves}, {"moved_remote", "moved_local"})

    def test_the_words_of_a_link_at_risk(self):
        class Risk:
            opened, successor = 4, ""
        self.assertEqual(plan_text.opened(Risk.opened), "Opened 4 times")
        self.assertEqual(plan_text.opened(1), "Opened 1 time")
        self.assertEqual(plan_text.link_successor(Risk), "")
        Risk.successor = "albums/2026"
        self.assertIn("“albums/2026”", plan_text.link_successor(Risk))

    def test_the_words_are_written_in_one_place(self):
        words = set(literals(SRC / "app" / "plan_text.py"))
        words -= {""}
        again = sorted(f"{path.relative_to(SRC)}: {word}" for path in SRC.rglob("*.py") if path.name != "plan_text.py"
                       for word in words & set(literals(path)) if " " in word)
        self.assertEqual(again, [])
        self.assertIn("Opened {n} time", words)


if __name__ == "__main__":
    unittest.main()
