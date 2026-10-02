"""Every upper-air chart's key names each layer on it -- the heights, the
fill's own contours, the isotherms, the barbs, the vort maxima -- ahead of
the jet cores or trough/ridge axes the level adds (Evan, 2026-10-02, at the
500 mb WV/vort chart whose key read "Trough Axis / Ridge" alone: "remember
how you put more stuff in the legend on the sfc chart? do the same with
these"). The vort-max stamp is half the ink it was ("they clutter the
maps. thinner at least")."""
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
import inspect

import matplotlib

matplotlib.use("Agg")

import matplotlib.pyplot as plt                               # noqa: E402
import numpy as np                                            # noqa: E402
import pytest                                                 # noqa: E402
from matplotlib.collections import LineCollection             # noqa: E402

import weather_maps as wm                                     # noqa: E402


@pytest.fixture
def fig():
    f = plt.figure(figsize=(12.6, 8.4))
    yield f
    plt.close(f)


def _drawn(fig, leg):
    fig.canvas.draw()
    out = {}
    for column in leg._legend_handle_box.get_children():
        for entry in column.get_children():
            area, text = entry.get_children()
            out[text.get_text()] = area.get_children()
    return out


def test_height_key_names_the_level_and_its_ladder():
    assert wm.height_key(50000).get_label() == "500 mb Heights (6 dam)"
    assert wm.height_key(85000).get_label() == "850 mb Heights (4 dam)"
    assert wm.height_key(30000).get_label() == "300 mb Heights (4 dam)"
    assert wm.height_key(92500).get_label() == "925 mb Heights (3 dam)"
    assert wm.height_key(100000) is None          # no ladder, no entry


def test_tier_swatch_shows_every_tier_in_the_family_dash_and_casing(fig):
    cols = ['#FFA500', '#FFD700', '#32CD32']
    keys = [wm.tier_key('Isohumes (10 %)', cols),
            wm.tier_key('LLJ 45 / 55 / 65 kt', cols[:2], dashed=False,
                        casing=None)]
    leg = fig.legend(handles=keys, loc='center')
    drawn = _drawn(fig, leg)
    (lc,) = drawn['Isohumes (10 %)']
    assert isinstance(lc, LineCollection)
    assert len(lc.get_segments()) == 3
    got = [matplotlib.colors.to_hex(c) for c in lc.get_colors()]
    assert got == [c.lower() for c in cols]
    assert lc.get_path_effects()                  # the family's casing
    (solid,) = drawn['LLJ 45 / 55 / 65 kt']
    assert len(solid.get_segments()) == 2
    assert not solid.get_path_effects()           # ...or none, when it has none


def test_vort_max_key_and_stamp_share_one_smaller_thinner_x():
    k = wm.vort_max_key()
    assert k.get_marker() == 'X'
    assert k.get_markersize() == wm.VORT_MAX_MS < 14
    assert k.get_markeredgewidth() == wm.VORT_MAX_MEW < 2
    assert wm.VORT_MAX_FS < 10
    src = inspect.getsource(wm.generate_upper_air_map)
    stamp = src[src.index("if plot_vort_max and variable == 'vorticity'"):]
    stamp = stamp[:stamp.index('layer_keys.append(vort_max_key())')]
    assert 'markersize=VORT_MAX_MS' in stamp
    assert 'markeredgewidth=VORT_MAX_MEW' in stamp
    assert 'fontsize=VORT_MAX_FS' in stamp
    assert 'markersize=14' not in stamp


def test_every_upper_air_layer_hands_the_key_an_entry():
    src = inspect.getsource(wm.generate_upper_air_map)
    # The band is reserved on EVERY chart, two rows on the jet chart.
    assert 'if (_key_jets or _key_axes) else (SFC_FIG_IN' not in src
    assert '_key_rows = 2 if _key_jets else 1' in src
    for layer in ('height_key(level)',
                  "tier_key('Isotachs (kt)'",
                  "'Theta-e (5 K)'", "'Isotachs (20 kt)'",
                  'f"Isotherms ({_iso.get(\'levels_interval\', 2)}',
                  "tier_key('Isohumes (10 %)'",
                  "tier_key('LLJ 45 / 55 / 65 kt'",
                  'vort_max_key()',
                  "f'{int(level) // 100} mb Wind (kt)'",
                  "'850\\u2013200 mb Shear (kt)' if variable == 'dl_shear'"):
        assert layer in src, layer
    # The layers lead, the level's own jets/axes follow, under one title.
    assert 'key_handles = [k for k in layer_keys if k is not None] + key_handles' in src
    assert "('Forecast' if 'Forecast' in title else 'Analysis')" in src
    assert 'rows=_key_rows, floor_frac=UA_CB_TOP_FRAC' in src


def test_the_isotherm_entry_wears_each_charts_own_colors():
    """The vorticity chart's isotherms run gold on gold; the temperature
    chart's wear the dark-grey casing; RH's are drawn every 4 C. Over
    water-vapor imagery the vorticity chart's NUMBERS are the house cyan
    (Evan, 2026-10-02) and its line stays gold, so the key swatch does too."""
    src = inspect.getsource(wm.generate_upper_air_map)
    assert "_iso = dict(cold_color='#FFD700', warm_color='#FFD700')" in src
    assert "_iso['label_color'] = BANNER_ACCENT" in src
    assert "_iso = dict(casing_color='#383838')" in src
    assert "_iso = dict(levels_interval=4, alpha=0.6)" in src
    assert "draw_isotherms(ax, grid_x, grid_y, temp_c, **_iso)" in src
    k = wm.tier_key("Isotherms (2 °C)", ['#FFD700', '#FFD700'])
    assert k.colors == ['#FFD700', '#FFD700'] and k.dashed and k.casing == 'black'
    assert "_iso.get('cold_color', '#00BFFF')" in src, \
        "the key swatch reads the LINE colour; label_color must not reach it"


def test_wv_isotherm_numbers_are_house_cyan_on_a_gold_line():
    """label_color colours every number and nothing else: the dashed line
    keeps its tier colour and the casing stays black."""
    import matplotlib
    matplotlib.use('Agg')
    import matplotlib.pyplot as plt
    import cartopy.crs as ccrs
    from matplotlib.colors import to_hex
    x, y = np.meshgrid(np.linspace(-100, -80, 30), np.linspace(30, 45, 30))
    t = -30.0 + (y - 30.0) * 1.2                       # -30 … -12 °C, all cold
    fig = plt.figure(figsize=(4, 3))
    ax = fig.add_subplot(1, 1, 1, projection=ccrs.PlateCarree())
    ax.set_extent([-100, -80, 30, 45], crs=ccrs.PlateCarree())
    wm.draw_isotherms(ax, x, y, t, cold_color='#FFD700', warm_color='#FFD700',
                      label_color=wm.BANNER_ACCENT)
    labels = [a for a in ax.texts if '°C' in a.get_text()]
    assert labels, "no isotherm number was placed"
    assert {to_hex(a.get_color()).upper() for a in labels} == {wm.BANNER_ACCENT.upper()}
    lines = [c for c in ax.collections if c.get_linestyle() and c.get_linestyle()[0][1]]
    assert lines and all(to_hex(c.get_edgecolor()[0]).upper() == '#FFD700' for c in lines)
    plt.close(fig)
