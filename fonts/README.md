# FrostByte bundled fonts

The typefaces the written products (forecast discussion cards, briefings) are
designed in. `fb_glass_card.py` registers everything in this directory with
matplotlib at import, so **nothing here has to be installed on the machine** —
no `fc-cache`, no sudo, no per-environment font cache, and the packaged
Windows/Linux builds render identically to a dev checkout.

| Family | Weights | Used for |
|---|---|---|
| Exo 2 | 400, 600, 700, 800 | titles, section heads, stat values |
| Inter | 400, 600, 700 | body copy |
| JetBrains Mono | 400, 700 | metadata chips, timestamps, footers |

All three are SIL Open Font License 1.1; the licenses ship beside them as
`OFL-*.txt` and must stay with any redistributed build.

## Two rules if you add or replace a face

**Static instances only — never a variable font.** matplotlib reads a variable
font's default instance and nothing else, so a `Family[wght].ttf` gives you
Regular and then *silently substitutes* when something asks for bold. The only
sign is a warning that is easy to scroll past:

    findfont: Failed to find font weight bold, now using 500.

That is this machine's Roboto, which registers 400 and 500 and no bold face.
One file per weight, always. Google Fonts' `css2` API serves static per-weight
TTFs if you request it with an old browser User-Agent; the `download?family=`
endpoint returns the site's HTML, not a zip.

**Check glyph coverage before relying on a character.** These are text faces,
not DejaVu — they do not cover everything. Known gaps that already caused bugs:

    JetBrains Mono   no U+2009 THIN SPACE
    Exo 2            no U+2192 RIGHTWARDS ARROW

The thin space is why letter-spacing is done by walking characters
(`tracked_width` / `Card.text(spacing=...)`) instead of interleaving filler
glyphs — the usual matplotlib trick turned every chip and caption into tofu the
moment these fonts landed. Check with:

    python3 -c "import fb_glass_card as G; from matplotlib.font_manager import findfont, FontProperties; from matplotlib.ft2font import FT2Font; print(0x2192 in FT2Font(findfont(FontProperties(family='Exo 2'))).get_charmap())"
