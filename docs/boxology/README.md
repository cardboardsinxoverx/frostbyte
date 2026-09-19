# Boxology preprint, revision 3: the paper, its results and track data

The per-run results behind every number in sections 9-10 of the Boxology
preprint, the typhoon track drawn on its figures, and the commands that made
both.

- `boxology_preprint.pdf` / `.tex`, `figs/` — the manuscript (revision 3, EarthArXiv
  version 3) and the six figures it includes. The PDF is the pdfLaTeX build of this
  source; rebuild with `pdflatex boxology_preprint.tex` from this directory. The
  availability statement carries the public repository
  (https://github.com/cardboardsinxoverx/boxology), its Zenodo archive
  (https://doi.org/10.5281/zenodo.22844862), and the companion technical reference
  (https://doi.org/10.5281/zenodo.22844942); no placeholders remain. The manuscript
  and figures are CC BY 4.0, unlike the code.
- `results/verify_12cycles_4windows.json` / `.log` — sec. 9, 12 cycles x 4 windows (48 runs)
- `results/consistency_fig3_2026090712.json` — sec. 10, the three consistency checks on the Figure 3 case
- `krovanh_jma_track.csv` — Krovanh (2624), Japan Meteorological Agency track data as archived by
  Digital Typhoon, National Institute of Informatics (https://agora.ex.nii.ac.jp/digital-typhoon/),
  retrieved 18 September 2026

The code is at the repository root: `fb_boxology.py` (renderer), `fb_boxfcst.py`
(trajectory operator), `boxology_verify.py` (harness), `boxology_figures.py`
(figures), `fb_gfsarchive.py` (archive reader).

## Regenerate (from the repository root)

    T=docs/boxology/krovanh_jma_track.csv ; F=docs/boxology/figs
    python boxology_figures.py compare  --cycle 2026090712 --extent=-150,-85,10,50 --out $F/fig1_conus_sep07.png
    python boxology_figures.py chart    --cycle 2026090712 --extent=90,172,5,50 --track $T --jet 300 --out $F/fig2_wpac_sep07.png
    python boxology_figures.py chart    --cycle 2026090712 --extent=10,178,-65,-10 --dp 4 --jet 300 --out $F/fig3_sh_sep07.png
    python boxology_figures.py sequence --cycles 2026090700,2026090712,2026090800,2026090900 --extent=122,158,20,46 --track $T --out $F/fig4_krovanh_sequence.png
    python boxology_figures.py sequence --cycles 2026090700,2026090712,2026090800,2026090900 --extent=122,158,20,46 --track $T --jet 300 --jet-panels --out $F/fig4b_krovanh_300hpa.png
    python boxology_figures.py chart    --cycle 2026091800 --extent=-126,-66,23,52 --out $F/fig6_transport_conus.png

    # sec. 9: 12 cycles x 4 windows (about 30 min, ~300 MB of byte-range reads, cached in cache/gfsarchive)
    python boxology_verify.py --window conus,europe,sindian,satlantic --omega \
        --cycle 2025101500,2025111512,2025121500,2026011512,2026021500,2026031512,2026041500,2026051512,2026061500,2026071512,2026081500,2026091512 \
        --json verify_12cycles_4windows.json
    # sec. 10: the three consistency checks on the Figure 3 case
    python boxology_verify.py --cycle 2026090712 --consistency=10,172,-65,-10 --json consistency_fig3_2026090712.json

Any past date works the same way (the archive goes back to 2021):
`boxology_figures.py chart --cycle YYYYMMDDHH --extent=W,E,S,N --out x.png` (add `--jet 300` for the upper-air panel).

All fields are operational NCEP GFS 0.25-degree analyses read by byte range from the
NOAA Open Data Dissemination archive (https://noaa-gfs-bdp-pds.s3.amazonaws.com).
