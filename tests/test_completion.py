import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "completions" / "branchweft.bash"
CLI = ROOT / "src" / "branchweft" / "cli.py"
FLAG = re.compile(r"--[a-z][a-z-]*")


def cli_flags():
    return set(FLAG.findall(CLI.read_text(encoding="utf-8"))) | {"--help"}


class CompletionTests(unittest.TestCase):
    def test_script_covers_parser_flags(self):
        text = SCRIPT.read_text(encoding="utf-8")
        for flag in cli_flags():
            self.assertIn(flag, text)

    def test_script_has_no_stale_flags(self):
        text = SCRIPT.read_text(encoding="utf-8")
        found = set(FLAG.findall(text))
        self.assertEqual(found - cli_flags(), set())

    def test_script_registers_completion(self):
        text = SCRIPT.read_text(encoding="utf-8")
        self.assertIn("complete -F _branchweft branchweft", text)
        self.assertIn("mark", text)


if __name__ == "__main__":
    unittest.main()
