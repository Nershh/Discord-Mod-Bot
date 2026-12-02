"""Checks on the voice room control panel's layout that don't need Discord.

Discord refuses a message whose buttons and menus don't fit its grid (5 rows, 5 buttons per row, a menu fills a
whole row), and a persistent view needs a unique custom_id on every part. Getting that wrong would only show
up when the bot starts, so it is checked here from the source code.
"""

import ast
import pathlib
import unittest

SOURCE = pathlib.Path(__file__).resolve().parent.parent / "modbot" / "cogs" / "voice.py"


def _panel_items():
    """(kind, keywords) for every @discord.ui.button / @discord.ui.select inside VoiceControlView."""
    tree = ast.parse(SOURCE.read_text(encoding="utf-8"))
    view = next(n for n in tree.body if isinstance(n, ast.ClassDef) and n.name == "VoiceControlView")
    prefix = next(
        n.value.value
        for n in tree.body
        if isinstance(n, ast.Assign) and any(getattr(t, "id", "") == "PANEL_ID" for t in n.targets)
    )
    items = []
    for function in (n for n in view.body if isinstance(n, ast.AsyncFunctionDef)):
        for decorator in function.decorator_list:
            if isinstance(decorator, ast.Call) and isinstance(decorator.func, ast.Attribute):
                if decorator.func.attr in ("button", "select"):
                    keywords = {}
                    for keyword in decorator.keywords:
                        value = keyword.value
                        if isinstance(value, ast.Constant):
                            keywords[keyword.arg] = value.value
                        elif (
                            isinstance(value, ast.BinOp)
                            and isinstance(value.left, ast.Name)
                            and value.left.id == "PANEL_ID"
                            and isinstance(value.right, ast.Constant)
                        ):
                            keywords[keyword.arg] = prefix + value.right.value
                    items.append((decorator.func.attr, function.name, keywords))
    return items


class VoicePanelLayoutTests(unittest.TestCase):
    def setUp(self):
        self.items = _panel_items()

    def test_the_panel_has_the_controls_we_expect(self):
        names = {name for _, name, _ in self.items}
        self.assertEqual(
            names, {"lock", "unlock", "hide", "show", "rename", "limit", "claim", "allow", "block", "give"}
        )

    def test_every_part_has_its_own_short_custom_id(self):
        ids = [keywords.get("custom_id") for _, _, keywords in self.items]
        self.assertTrue(all(isinstance(i, str) and 0 < len(i) <= 100 for i in ids), ids)
        self.assertEqual(len(ids), len(set(ids)), "custom_ids must be unique")

    def test_it_fits_discords_grid(self):
        rows: dict[int, int] = {}
        for kind, name, keywords in self.items:
            row = keywords.get("row")
            self.assertIsInstance(row, int, f"{name} needs an explicit row")
            self.assertTrue(0 <= row <= 4, f"{name}: row {row}")
            rows[row] = rows.get(row, 0) + (5 if kind == "select" else 1)  # a menu fills its whole row
        self.assertTrue(all(width <= 5 for width in rows.values()), rows)
        self.assertLessEqual(len(self.items), 25)

    def test_texts_fit_discords_limits(self):
        for kind, name, keywords in self.items:
            if kind == "button":
                self.assertLessEqual(len(keywords.get("label", "")), 80, name)
            else:
                self.assertLessEqual(len(keywords.get("placeholder", "")), 150, name)


if __name__ == "__main__":
    unittest.main()
