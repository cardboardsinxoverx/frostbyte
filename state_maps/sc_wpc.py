#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""South Carolina WPC Excessive Rainfall Outlook map (Day 1 / 2 / 3).
Thin wrapper over the shared state_ero implementation.

    .venv-1/bin/python sc_wpc.py            # Day 1
    .venv-1/bin/python sc_wpc.py --day 2    # Day 2
"""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state_ero import generate_state_ero


def _day_from_argv(argv):
    """--day N | -d N | a bare trailing 1/2/3; defaults to Day 1."""
    for i, a in enumerate(argv):
        if a in ("--day", "-d") and i + 1 < len(argv):
            return argv[i + 1]
        if a.startswith("--day="):
            return a.split("=", 1)[1]
    bare = [a for a in argv if not a.startswith("-")]
    return bare[0] if bare else 1


if __name__ == "__main__":
    generate_state_ero("sc", _day_from_argv(sys.argv[1:]))
