"""Unit tests for action:prompt_text decoding.

A macro prompt may send several ``prompt_text`` lines; all of them are shown,
like in Mainsail and Fluidd, and ``prompt_begin`` starts a new text.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

try:
    from ks_includes.widgets.prompts import Prompt
except Exception:  # pragma: no cover -- gi/Gtk unavailable
    Prompt = None


@unittest.skipIf(Prompt is None, "Gtk unavailable")
class PromptTextTest(unittest.TestCase):
    def prompt(self):
        # decode() needs no widgets; skip __init__, which creates a Gtk.Box
        p = Prompt.__new__(Prompt)
        p.window_title = "KlipperScreen"
        p.text = p.header = ""
        p.buttons = []
        return p

    def test_all_lines_are_kept(self):
        p = self.prompt()
        p.decode("prompt_begin Test")
        p.decode("prompt_text line one")
        p.decode("prompt_text line two")
        self.assertEqual(p.text, "line one\nline two")

    def test_begin_starts_a_new_text(self):
        p = self.prompt()
        p.decode("prompt_begin First")
        p.decode("prompt_text old")
        p.decode("prompt_begin Second")
        p.decode("prompt_text new")
        self.assertEqual(p.text, "new")

    def test_bare_prompt_text_is_not_shown_literally(self):
        p = self.prompt()
        p.decode("prompt_begin Test")
        p.decode("prompt_text")
        self.assertEqual(p.text, "")

    def test_text_containing_the_keyword(self):
        p = self.prompt()
        p.decode("prompt_begin Test")
        p.decode("prompt_text use prompt_text to add a line")
        self.assertEqual(p.text, "use prompt_text to add a line")


if __name__ == "__main__":
    unittest.main()
