# FrostByte User Guide

A ~95-page landscape practical guide to the FrostByte app: a tour of the interface, then
a walkthrough of every product family, with real screenshots. Source-controlled and
rebuildable (the old `FrostByte_User_Guide.pdf` and `FrostByte-Install-Guide.pdf` at the
repo root had no source, still said v0.1.0, and shipped inside both installers; they were
removed at 0.4.0 and this supersedes them). Screenshots are live captures: UI shots come from the app itself
(offscreen `QWidget.grab()`), product figures from the same CLI commands the GUI spawns,
downsampled to ≤1024--1500 px 8-bit palette PNGs.

## Rebuild the PDF

Built with **Tectonic** (self-contained XeLaTeX):

```bash
cd docs/userguide && tectonic frostbyte_userguide.tex
```

Produces `frostbyte_userguide.pdf`. If `tectonic` isn't on PATH it's at
`~/.local/bin/tectonic`.

## Layout

- `frostbyte_userguide.tex` — master (shares the theory reference's design system)
- `frontmatter/` — title page (uses the FrostByte emblem), quick-start card
- `chapters/01..12` — one file per chapter
- `img/` — screenshots (extracted from the previous guide, downsampled + palette-optimized)

## In-app buttons

The app opens this guide and the math reference from the **Jobs** bar (visible on every
tab): **📕 User Guide** → `docs/userguide/frostbyte_userguide.pdf`, **📐 Theory & Math**
→ `docs/theory/frostbyte_theory.pdf`. Wiring is in `frostbyte_gui.py` (`_open_user_guide`
/ `_open_theory` / `_open_doc`, constants `USER_GUIDE_PDF` / `THEORY_PDF`).

## The GUIDES/ link

`GUIDES/frostbyte_userguide.pdf` is a convenience symlink back to this directory so the
guide sits beside the reading guides. It is **untracked on purpose** (see `.gitignore`):
git stores it as a symlink, and a Windows checkout without `core.symlinks` turns that
into a 41-byte text file holding the target path — a stub that looks like a PDF and opens
as garbage. This directory holds the only real copy, and it is what the app and the
installer stage ship. Recreate the link locally with:

```bash
ln -sfn ../docs/userguide/frostbyte_userguide.pdf GUIDES/
```
