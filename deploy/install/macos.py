#!/usr/bin/env python3
"""Source-tree launcher for the packaged macOS installer."""

from pathlib import Path
import sys


_repository_root = Path(__file__).resolve().parents[2]
if str(_repository_root) not in sys.path:
    sys.path.insert(0, str(_repository_root))

from src.collector.macos_install import main


if __name__ == "__main__":
    raise SystemExit(main())
