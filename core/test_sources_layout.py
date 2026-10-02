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
import shutil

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


def _without(dirs):
    """sys.path with `dirs` taken out, restored on the way back."""
    import contextlib

    @contextlib.contextmanager
    def ctx():
        saved = list(_sys.path)
        _sys.path[:] = [d for d in _sys.path
                        if os.path.abspath(d or ".") not in dirs]
        try:
            yield
        finally:
            _sys.path[:] = saved
    return ctx()


def test_install_never_puts_the_off_path_folders_on():
    """state_maps/ carries its own crtm_helper.py and pyCRTM.py, which shadow
    tools/ for its own scripts and must not shadow anything else.

    Asserted against what install() DOES, not against the ambient sys.path:
    a state_maps script puts its own folder first on purpose, and so does
    pytest when it collects state_maps/test_*.py, so "nothing anywhere ever
    put it there" is not the rule and a test that says so fails on how it was
    invoked rather than on anything real."""
    off = [os.path.join(ROOT, n) for n in fb_sources.NOT_ON_PATH]
    for n, d in zip(fb_sources.NOT_ON_PATH, off):
        assert os.path.isdir(d), n
        assert n not in fb_sources.FOLDERS, \
            "%s is named as both on and off the path" % n
    with _without({os.path.abspath(d) for d in off}):
        fb_sources.install()
        on = {os.path.abspath(d or ".") for d in _sys.path}
        for n, d in zip(fb_sources.NOT_ON_PATH, off):
            assert os.path.abspath(d) not in on, \
                "install() put %s/ on sys.path; it now shadows the real ones" % n


def test_source_refuses_what_is_not_ours():
    """It is asked for a path about to be read as FrostByte source. A stdlib
    or site-packages hit would be a confusing way to learn otherwise."""
    for name in ("os", "sys", "json", "pytest", "no_such_frostbyte_module"):
        with pytest.raises(ImportError):
            fb_sources.source(name)


def test_source_refuses_a_module_under_the_root_but_outside_a_source_folder():
    """The rule is "in the root or in a source folder", NOT "somewhere under
    the root" -- which is a real distinction here, because the virtualenv
    lives INSIDE the project directory. `.venv-1/lib/.../site-packages/` is
    under the root, so the looser rule accepted every third-party package in
    it: source("pytest") returned pytest's own __init__.py and the caller read
    it as FrostByte source. Asserted with a directory of our own making, so it
    holds on a box whose venv lives somewhere else."""
    import tempfile
    sandbox = tempfile.mkdtemp(prefix=".not-a-source-folder-", dir=ROOT)
    try:
        name = "frostbyte_not_really_one_of_ours"
        with open(os.path.join(sandbox, name + ".py"), "w") as fh:
            fh.write("# close enough to fool a path prefix check\n")
        _sys.path.insert(0, sandbox)
        try:
            with pytest.raises(ImportError):
                fb_sources.source(name)
        finally:
            _sys.path.remove(sandbox)
    finally:
        shutil.rmtree(sandbox, ignore_errors=True)


def test_every_path_source_hands_back_is_in_a_source_dir():
    """The invariant behind both of the above, over the real tree.

    Run with the off-path folders removed, which is the condition app code
    actually runs under: state_maps/ holds a crtm_helper.py of its own, so
    with it on sys.path source("crtm_helper") reaches that one instead of
    tools/ -- correctly refused, but it makes this assertion about how pytest
    was invoked rather than about the tree."""
    off = {os.path.abspath(os.path.join(ROOT, n))
           for n in fb_sources.NOT_ON_PATH}
    with _without(off):
        for folder in fb_sources.FOLDERS:
            for f in sorted(os.listdir(os.path.join(ROOT, folder))):
                if not f.endswith(".py"):
                    continue
                got = fb_sources.source(f[:-3])
                assert os.path.dirname(got) in fb_sources._SOURCE_DIRS, got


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


def test_c_prelude_finds_our_modules_from_any_cwd(tmp_path):
    """A `python -c` child is not an entry point: no portable-paths block, and
    only the cwd on its path. `import sat` failed there even with cwd=ROOT
    (sat lives in engine/), which knocked every tropical composite IR back to
    GeoColor. C_PRELUDE has to work without leaning on the cwd at all."""
    import subprocess
    import sys
    r = subprocess.run(
        [sys.executable, "-c", fb_sources.C_PRELUDE + "import sat; print(sat.__file__)"],
        cwd=str(tmp_path), capture_output=True, text=True, timeout=120)
    assert r.returncode == 0, r.stderr[-400:]
    assert os.path.dirname(r.stdout.strip()) == os.path.join(ROOT, "engine")


def _c_snippet_names(tree):
    """Names passed straight after a '-c' in any list literal in `tree`."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.List):
            elts = node.elts
            for a, b in zip(elts, elts[1:]):
                if (isinstance(a, ast.Constant) and a.value == "-c"
                        and isinstance(b, ast.Name)):
                    names.add(b.id)
    return names


def test_every_c_snippet_starts_with_the_prelude():
    """Every `[python, '-c', <name>]` in the app's own source builds <name>
    on fb_sources.C_PRELUDE. Tests are exempt: their snippets set up their
    own paths and some deliberately run without ours."""
    bare = []
    for folder in fb_sources.FOLDERS:
        for f in sorted(os.listdir(os.path.join(ROOT, folder))):
            if not f.endswith(".py") or f.startswith("test_"):
                continue
            rel = "%s/%s" % (folder, f)
            src = open(os.path.join(ROOT, rel), encoding="utf-8",
                       errors="replace").read()
            if "'-c'" not in src and '"-c"' not in src:
                continue
            tree = ast.parse(src)
            names = _c_snippet_names(tree)
            for node in ast.walk(tree):
                if (isinstance(node, ast.Assign)
                        and any(isinstance(t, ast.Name) and t.id in names
                                for t in node.targets)
                        and "C_PRELUDE" not in ast.unparse(node.value)):
                    bare.append("%s:%d" % (rel, node.lineno))
    assert not bare, (
        "`python -c` snippets without fb_sources.C_PRELUDE cannot import our "
        "modules: %s" % bare)
