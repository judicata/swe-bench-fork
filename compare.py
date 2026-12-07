#!/usr/bin/env python3
"""See src/swebv_fork/report.py."""
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent / "src"))
from swebv_fork.report import compare_main  # noqa: E402

raise SystemExit(compare_main())
