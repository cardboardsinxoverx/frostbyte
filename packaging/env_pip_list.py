#!/usr/bin/env python
"""Print environment.yml's `pip:` section as plain requirements, one per line.

The local build scripts reuse the `fb` env between runs and sync it with
`micromamba install / conda env update -f environment.yml` -- but those can
skip the yml's pip: section on an EXISTING env. The scripts pipe this output
into `python -m pip install` so the pip layer stays spec-true as well.

Editable/vendored entries (./SHARPpy style) are skipped -- those ship as
wheels in packaging/wheels/ and are installed separately.
"""
import os
import re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

inside = False
pip_indent = None
with open(os.path.join(REPO, "environment.yml"), encoding="utf-8") as fh:
    for line in fh:
        if not inside:
            m = re.match(r'(\s*)-\s*pip\s*:\s*$', line)
            if m:
                inside = True
                pip_indent = len(m.group(1))
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        m = re.match(r'(\s*)-\s+(\S.*?)\s*$', line)
        # The section ends at the first item NOT indented deeper than `- pip:`.
        if not m or len(m.group(1)) <= pip_indent:
            break
        req = m.group(2)
        if not req.startswith("./"):
            print(req)
