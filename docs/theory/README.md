# FrostByte — Mathematical & Physical Foundations

A ~64-page technical reference deriving the governing equations, numerical
methods, and physical parameterizations behind every FrostByte product,
organized by scientific domain (20 chapters in 7 parts). Every formula and
constant is transcribed directly from the production source.

## Rebuild the PDF

The document is written for **Tectonic** (self-contained XeLaTeX). From this
directory:

```bash
tectonic frostbyte_theory.tex
```

This produces `frostbyte_theory.pdf`. Tectonic fetches any missing TeX packages
into its cache on first run (needs network once); subsequent builds are offline.

If `tectonic` is not on your PATH, the binary lives at `~/.local/bin/tectonic`.

## Layout

- `frostbyte_theory.tex` — master file (preamble, design system, part/chapter list)
- `frontmatter/` — title page, colophon, notation table
- `chapters/01..20` — one file per chapter
- `references.bib` — primary-literature bibliography (BibTeX)

## Design

Palatino (TeX Gyre Pagella) text with matched Pagella Math; Heros headings;
FrostByte ice/navy/cyan palette; `tcolorbox` Model / Constants / Products /
Implementation callouts; TikZ + pgfplots figures.
