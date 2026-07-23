# FrostByte User Guide

A ~32-page practical guide to the FrostByte app: a tour of the interface, then a
walkthrough of every product family, with real screenshots. Source-controlled and
rebuildable (the old `FrostByte_User_Guide.pdf` at the repo root had no source and is
superseded by this).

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
