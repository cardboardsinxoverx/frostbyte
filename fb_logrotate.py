#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""
FrostByte log rotation -- the rota logs stop growing forever.

Three logs live in the checkout root and nothing has ever trimmed them:
goes_prefetch.log (cron, every 10 minutes), watch_wpac.log (every 30) and
fbyt_verify.log (eight times a day). At the time this was written they were
17.5 MB, 3.4 MB and 5.6 MB and had only one direction to go. None of it is
precious -- it is the last few runs anyone ever reads -- but "append forever"
has no end state, and the one it eventually finds is a full disk on the box
that also holds the output tree.

COPY-TRUNCATE, NOT RENAME
-------------------------
The obvious rotation is rename-and-recreate. It is wrong for at least one of
these three. goes_prefetch.log is written by a CRON REDIRECT --

    */10 * * * * ... goes_prefetch.py ... >> /path/goes_prefetch.log 2>&1

-- so the shell opens the file and hands the process an already-open fd. Rename
that file and the running process keeps writing to the renamed inode, because
an fd follows the inode and not the name; this run's output silently lands in
the .1 file. Copy-truncate keeps the inode: the contents are copied aside and
the original is truncated to zero, so the open fd carries on writing into the
same file, from the top. That is what logrotate's own copytruncate mode is for,
and it is the only mode that is correct for all three callers.

The cost of copy-truncate is a race: anything written between the copy and the
truncate is lost. For a log written a few times an hour by one cron job holding
a flock, that window is not worth engineering around.

USE
---
From a shell script, before it starts appending:

    "$PY" fb_logrotate.py "$LOG" --max-mb 20 --keep 3

From inside a program that was handed a redirected stdout:

    import fb_logrotate; fb_logrotate.rotate_own_output(max_mb=20, keep=3)

Both are no-ops until the file is over the cap, so they are cheap to call on
every single run, which is the only way rotation ever actually happens.
"""

from __future__ import annotations

import argparse
import os
import shutil
import sys

DEFAULT_MAX_MB = 20
DEFAULT_KEEP = 3


def rotate(path, max_mb=DEFAULT_MAX_MB, keep=DEFAULT_KEEP):
    """Copy-truncate `path` if it is larger than max_mb. Returns True if it
    rotated. Never raises -- a log that cannot be rotated must not take down
    the run that was about to write to it."""
    try:
        if not os.path.isfile(path):
            return False
        cap = int(max_mb * 1024 * 1024)
        if cap <= 0 or os.path.getsize(path) <= cap:
            return False

        # Shuffle the generations down: .2 -> .3, .1 -> .2, ...
        for n in range(int(keep), 0, -1):
            older = "%s.%d" % (path, n + 1)
            cur = "%s.%d" % (path, n)
            if n == int(keep) and os.path.exists(cur):
                os.remove(cur)                       # the oldest falls off
            elif os.path.exists(cur):
                os.replace(cur, older)

        if int(keep) >= 1:
            shutil.copy2(path, "%s.1" % path)

        # Truncate in place so an already-open append fd keeps working.
        with open(path, "r+b") as fh:
            fh.truncate(0)
        return True
    except Exception:
        return False


def rotate_own_output(max_mb=DEFAULT_MAX_MB, keep=DEFAULT_KEEP, stream=None):
    """Rotate the regular file this process's stdout is redirected into.

    Does nothing when stdout is a terminal or a pipe, so running the program by
    hand never touches anything on disk."""
    try:
        fh = stream or sys.stdout
        fd = fh.fileno()
        st = os.fstat(fd)
        if not os.path.isfile("/proc/self/fd/%d" % fd):
            return False
        if not (st.st_mode & 0o170000) == 0o100000:   # S_IFREG
            return False
        path = os.readlink("/proc/self/fd/%d" % fd)
        if not path or path.endswith(" (deleted)"):
            return False
        return rotate(path, max_mb=max_mb, keep=keep)
    except Exception:
        return False


def main(argv=None):
    p = argparse.ArgumentParser(
        description="Copy-truncate a log once it passes a size cap.")
    p.add_argument("path", help="the log file")
    p.add_argument("--max-mb", type=float, default=DEFAULT_MAX_MB,
                   help=f"rotate once larger than this (default {DEFAULT_MAX_MB})")
    p.add_argument("--keep", type=int, default=DEFAULT_KEEP,
                   help=f"generations to keep (default {DEFAULT_KEEP})")
    p.add_argument("--quiet", action="store_true")
    args = p.parse_args(argv)
    did = rotate(args.path, max_mb=args.max_mb, keep=args.keep)
    if did and not args.quiet:
        print("rotated %s (kept %d generations)" % (args.path, args.keep))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
