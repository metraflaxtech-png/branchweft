import re
import unittest
from pathlib import Path

from branchweft.cli import build_parser

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "completions" / "branchweft.bash"


class CompletionTests(unittest.TestCase):
    def test_script_covers_parser_flags(self):
        text = SCRIPT.read_text(encoding="utf-8")
        parser = build_parser()
        flags = set()
        for action in parser._actions:
            flags.update(action.option_strings)
        for flag in flags:
            self.assertIn(flag, text)

    def test_script_has_no_stale_flags(self):
        text = SCRIPT.read_text(encoding="utf-8")
        parser = build_parser()
        known = {"--help", "--repo"}
        for action in parser._actions:
            known.update(action.option_strings)
        found = set(re.findall(r"--[a-z][a-z-]*", text))
        self.assertEqual(found - known, set())

    def test_script_registers_completion(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("complete -F _branchweft branchweft", text)
        self.assertIn("mark", text)


if __name__ == "__main__":
    unittest.main()
