"""Run the review action from the trusted action checkout, not the PR tree."""
from __future__ import annotations

import os
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from branchweft.action import main

if __name__ == "__main__":
    raise SystemExit(main(dict(os.environ)))
