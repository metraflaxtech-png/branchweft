import os
import re
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SCRIPT = ROOT / "scripts" / "branchweft.bash"
CLI = ROOT / "src" / "branchweft" / "cli.py"
FLAG = re.compile(r'add_argument\("(--[a-z][a-z-]*)"')


class CompletionTests(unittest.TestCase):
    def test_script_covers_parser_flags(self):
        flags = set(FLAG.findall(CLI.read_text(encoding="utf-8"))) | {"--help"}
        known = set(re.findall(r"--[a-z][a-z-]*", SCRIPT.read_text(encoding="utf-8")))
        self.assertEqual(known, flags)

    def test_script_registers_completion(self):
        self.assertIn("complete -F _branchweft branchweft", SCRIPT.read_text(encoding="utf-8"))

    @unittest.skipUnless(os.name != "nt" and shutil.which("bash"), "requires a Unix Bash shell")
    def test_completion_behavior(self):
        subprocess.run(["bash", "-n", str(SCRIPT)], check=True)
        with tempfile.TemporaryDirectory() as tmp:
            Path(tmp, "path with spaces").mkdir()
            Path(tmp, "report.html").touch()
            for words, expected in (
                (["--pre"], ["--preflight"]),
                (["mark", "--k"], ["--key"]),
                (["mark", "--j"], ["--json"]),
                (["mark", "--pre"], []),
                (["mr", "--pro"], ["--project"]),
                (["mr", "--review"], ["--reviewed"]),
                (["mr", "--repo", "pa"], ["path with spaces"]),
                (["mr", "--project", "gr"], []),
                (["--color", "a"], ["auto", "always"]),
                (["--since-mark", "--h"], ["--help", "--head", "--html"]),
                (["--repo", "pa"], ["path with spaces"]),
                (["--html", "rep"], ["report.html"]),
                (["ma"], ["mark"]),
            ):
                with self.subTest(words=words):
                    # Arguments remain literal and no startup files or extra completion helpers run.
                    command = 'source "$1"; shift; COMP_WORDS=(branchweft "$@"); COMP_CWORD=$(($#)); _branchweft; if (( ${#COMPREPLY[@]} )); then printf "%s\\n" "${COMPREPLY[@]}"; fi'
                    result = subprocess.run(
                        ["bash", "--noprofile", "--norc", "-c", command, "completion", str(SCRIPT), *words],
                        cwd=tmp, check=True, text=True, capture_output=True,
                    )
                    self.assertEqual(result.stdout.splitlines(), expected)
