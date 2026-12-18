#!/usr/bin/env python3
"""Every header bar of Spola comes from ui.header_bar(): a dialog with its
close button or, with Cancel and a button that confirms, without; a page of
the main window with the window's buttons, none on Windows (the system
title bar has them). Built directly in eighteen places with four shapes, a
new window could get the wrong one on Windows unseen (maintenance audit of
2026-12-06, MN-15)."""

import ast
import unittest
from unittest import mock

import _setup

GUI = _setup.ROOT / "src" / "spola" / "gui"


def direct_header_bars(files) -> list[str]:
    """file:line of every Adw.HeaderBar(...) built outside ui.header_bar,
    in `files`: (name, source) pairs."""
    found = []
    for name, source in files:
        tree = ast.parse(source)
        allowed: set[int] = set()
        if name == "ui.py":
            for node in tree.body:
                if isinstance(node, ast.FunctionDef) and node.name == "header_bar":
                    allowed = {n.lineno for n in ast.walk(node) if hasattr(n, "lineno")}
        for node in ast.walk(tree):
            if (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)
                    and node.func.attr == "HeaderBar" and node.lineno not in allowed):
                found.append(f"{name}:{node.lineno}")
    return found


def gui_files():
    # The shared release dialog owns its own header. Its full contents
    # are checked by the model's fingerprints, including that header.
    return [(path.name, path.read_text(encoding="utf-8")) for path in sorted(GUI.glob("*.py"))
            if path.name != "release_dialog.py"]


class HeaderBarsTest(unittest.TestCase):
    def test_no_header_bar_is_built_outside_the_helper(self):
        self.assertEqual(direct_header_bars(gui_files()), [])

    def test_the_check_finds_one_anywhere_but_in_the_helper(self):
        dialog = "from gi.repository import Adw\n\n\ndef build():\n    return Adw.HeaderBar(show_end_title_buttons=False)\n"
        helper = "from gi.repository import Adw\n\n\ndef header_bar():\n    return Adw.HeaderBar()\n"
        self.assertEqual(direct_header_bars([("new_dialog.py", dialog), ("ui.py", helper)]), ["new_dialog.py:5"])
        self.assertEqual(direct_header_bars([("other.py", helper)]), ["other.py:5"])


class ShapesTest(unittest.TestCase):
    def setUp(self):
        try:
            import gi
            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            from gi.repository import Adw  # noqa: F401
        except (ImportError, ValueError):
            self.skipTest("GTK 4 and libadwaita")
        from spola.gui import ui
        self.ui = ui

    def buttons(self, bar) -> tuple[bool, bool]:
        return bar.get_show_start_title_buttons(), bar.get_show_end_title_buttons()

    def test_the_shapes(self):
        for windows in (False, True):
            with self.subTest(windows=windows), mock.patch.object(self.ui, "WINDOWS", windows):
                self.assertEqual(self.buttons(self.ui.header_bar()), (True, True))
                self.assertEqual(self.buttons(self.ui.header_bar(close=False)), (False, False))
                self.assertEqual(self.buttons(self.ui.header_bar(page=True)), (not windows, not windows))


if __name__ == "__main__":
    unittest.main()
