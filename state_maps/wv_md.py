#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""WV Mesoscale Discussions map (SPC MCDs + WPC MPDs), frame-on-state.
Thin wrapper over the shared state_md implementation."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state_md import generate_state_md

if __name__ == "__main__":
    generate_state_md("wv")
