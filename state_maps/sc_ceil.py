#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""South Carolina cloud ceiling / flight category map.
Thin wrapper over the shared state_ceil implementation."""
import os
import sys
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from state_ceil import generate_state_ceil

if __name__ == "__main__":
    generate_state_ceil("sc")
