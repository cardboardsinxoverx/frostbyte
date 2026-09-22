#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""South Carolina surface visibility / flight category (fog) map.
Thin wrapper over the shared state_vis implementation."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state_vis import generate_state_vis

if __name__ == "__main__":
    generate_state_vis("sc")
