#!/usr/bin/env python
# -*- coding: utf-8 -*-
"""The flat module namespace still has to BE flat.

The reorg put the modules in folders and left their names alone, which only
works while no two folders hold the same filename: sys.path order would then
decide which one `import fb_paths` means, and that order is not something
anyone reasons about. These tests hold the tree to one file per name, and hold
fb_sources to describing the folders that actually exist.
"""
# --- FrostByte portable paths (auto-added) ---
import os as _os, sys as _sys
_fb_root = _os.environ.get('FROSTBYTE_HOME') or _os.path.dirname(_os.path.abspath(__file__))
while not _os.path.isfile(_os.path.join(_fb_root, 'fb_sources.py')) and _fb_root != _os.path.dirname(_fb_root):
    _fb_root = _os.path.dirname(_fb_root)
if _fb_root not in _sys.path:
    _sys.path.insert(0, _fb_root)
import fb_sources as _fb_sources
_fb_sources.install()
# --- end FrostByte paths ---
import ast
import collections
import os

import pytest

import fb_sources

ROOT = fb_sources.ROOT


def _modules_by_name():
    seen = collections.defaultdict(list)
    for folder in fb_sources.FOLDERS:
        d = os.path.join(ROOT, folder)
        for f in sorted(os.listdir(d)):
            if f.endswith(".py"):
                seen[f[:-3]].append("%s/%s" % (folder, f))
    for f in sorted(os.listdir(ROOT)):
        if f.endswith(".py"):
            seen[f[:-3]].append(f)
    return seen


def test_every_source_folder_exists():
    for folder in fb_sources.FOLDERS:
        assert os.path.isdir(os.path.join(ROOT, folder)), \
            "fb_sources.FOLDERS names %r, which is not a directory" % folder


def test_no_two_folders_hold_the_same_module_name():
    clashes = {n: paths for n, paths in _modules_by_name().items()
               if len(paths) > 1}
    assert not clashes, (
        "the same module name in two source folders -- sys.path order would "
        "silently pick one: %s" % clashes)


def test_the_folders_that_stay_off_the_path_stay_off_it():
    """state_maps/ carries its own crtm_helper.py and pyCRTM.py, which shadow
    tools/ for its own scripts and must not shadow anything else."""
    for name in fb_sources.NOT_ON_PATH:
        assert os.path.isdir(os.path.join(ROOT, name)), name
        assert name not in fb_sources.FOLDERS, \
            "%s is named as both on and off the path" % name
        for d in _sys.path:
            assert os.path.basename(os.path.normpath(d)) != name, \
                "%s/ is on sys.path; its modules now shadow the real ones" % name


def test_source_refuses_what_is_not_ours():
    """It is asked for a path about to be read as FrostByte source. A stdlib
    or site-packages hit would be a confusing way to learn otherwise."""
    for name in ("os", "sys", "json", "pytest", "no_such_frostbyte_module"):
        with pytest.raises(ImportError):
            fb_sources.source(name)


def test_source_finds_a_module_in_every_folder():
    for folder in fb_sources.FOLDERS:
        names = [f[:-3] for f in os.listdir(os.path.join(ROOT, folder))
                 if f.endswith(".py")]
        assert names, "source folder %r holds no modules" % folder
        got = fb_sources.source(names[0])
        assert got == os.path.join(ROOT, folder, names[0] + ".py"), \
            "fb_sources.source(%r) -> %s" % (names[0], got)


def test_launchpick_imports_nothing_local():
    """The launcher runs it with -I -S from the installed tree before it knows
    which tree to start. A local import would put that behind a second file."""
    path = os.path.join(ROOT, "core", "fb_launchpick.py")
    tree = ast.parse(open(path, encoding="utf-8").read(), filename=path)
    local = set()
    for node in ast.walk(tree):
        names = []
        if isinstance(node, ast.Import):
            names = [a.name.split(".")[0] for a in node.names]
        elif isinstance(node, ast.ImportFrom) and not node.level and node.module:
            names = [node.module.split(".")[0]]
        for n in names:
            try:
                origin = fb_sources.source(n)
            except ImportError:
                continue
            # find_spec sees the standard library too; only a file inside the
            # repo makes this a FrostByte dependency.
            if os.path.abspath(origin).startswith(ROOT + os.sep):
                local.add(n)
    assert not local, \
        "fb_launchpick.py imports FrostByte modules: %s" % sorted(local)


def test_every_moved_module_can_find_the_root():
    """Every .py in a source folder carries the portable-paths block, so it
    works when run as a script from any directory."""
    missing = []
    for folder in fb_sources.FOLDERS:
        for f in sorted(os.listdir(os.path.join(ROOT, folder))):
            if not f.endswith(".py"):
                continue
            rel = "%s/%s" % (folder, f)
            if rel == "core/fb_launchpick.py":      # deliberately standalone
                continue
            src = open(os.path.join(ROOT, rel), encoding="utf-8",
                       errors="replace").read()
            if "FrostByte portable paths" not in src:
                missing.append(rel)
    assert not missing, \
        "%d modules cannot find the root when run directly: %s" % (
            len(missing), missing[:10])
