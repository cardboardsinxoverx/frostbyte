"""Does the packed env put the ground where it is? Run by build-windows.yml
before the env is packed.

The env is solved fresh on every Windows build, so a new PROJ reaches the
installer with nobody choosing it. PROJ 9.8 did: it read cartopy's
PlateCarree (+ellps=WGS84 +a=6378137) as a sphere, and the 0.5.5-0.5.8 .exe
shipped with map lines ~21 km north of the radar and the Arctic and Antarctic
discs failing outright ("LinearRing not closed"). Every import still worked
and the app still opened, so no other check here saw it. environment.yml now
holds proj<9.8; this asks the question the pin answers, so the next
library that moves the ground fails the build instead of shipping.

Two checks, each a thing a shipped chart does:
  1. cartopy's lat/lon -> radar-frame (aeqd) must agree with pyproj's WGS84
     to a meter -- the radar pane's map lines against its echoes and GLM;
  2. a lat/lon grid up to the pole, projected onto NorthPolarStereo and
     contoured the way arctic_polar._pcontourf does, must draw.

Exit 0 when both hold, 1 (with the reason) when either does not.
"""
import sys

import numpy as np
import pyproj

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt   # noqa: E402
import cartopy.crs as ccrs        # noqa: E402

KHTX = (34.9306, -86.0833)        # the site test_nexrad_glm pins
ATL = (33.75, -84.39)


def check_radar_ground():
    lat0, lon0 = KHTX
    aeqd = ccrs.AzimuthalEquidistant(central_longitude=lon0,
                                     central_latitude=lat0)
    lons = np.array([lon0, ATL[1]])
    lats = np.array([lat0, ATL[0]])
    got = aeqd.transform_points(ccrs.PlateCarree(), lons, lats)[:, :2]
    t = pyproj.Transformer.from_crs("EPSG:4326", aeqd.proj4_init,
                                    always_xy=True)
    want = np.c_[t.transform(lons, lats)]
    off = float(np.abs(got - want).max())
    if not off < 1.0:
        return (f"cartopy places lat/lon {off / 1000:.1f} km from WGS84 on a "
                f"radar frame (site at {got[0].round(0).tolist()} m, not 0,0)")
    return None


def check_polar_disc():
    proj = ccrs.NorthPolarStereo(central_longitude=-100.0)
    lon, lat = np.meshgrid(np.arange(-180.0, 180.5, 1.0),
                           np.arange(20.0, 90.5, 1.0))
    z = 5500.0 + 60.0 * lat + 40.0 * np.cos(np.radians(3.0 * lon))
    fig = plt.figure(figsize=(4, 4), dpi=50)
    try:
        ax = fig.add_axes([0, 0, 1, 1], projection=proj)
        ax.set_extent([-180, 180, 20, 90], ccrs.PlateCarree())
        xy = proj.transform_points(ccrs.PlateCarree(), lon, lat)
        if not np.isfinite(xy[..., :2]).all():
            return "projecting a grid onto the polar disc gives non-finite points"
        ax.contourf(xy[..., 0], xy[..., 1], z, levels=12)
        fig.canvas.draw()
    except Exception as e:                                   # noqa: BLE001
        return f"the polar disc does not draw: {type(e).__name__}: {e}"
    finally:
        plt.close(fig)
    return None


def main():
    import cartopy
    print(f"PROJ {pyproj.proj_version_str}, pyproj {pyproj.__version__}, "
          f"cartopy {cartopy.__version__}")
    bad = [m for m in (check_radar_ground(), check_polar_disc()) if m]
    for m in bad:
        print("FAIL:", m)
    if bad:
        print("The env would ship maps in the wrong place. Pin the library "
              "that moved in environment.yml (see its proj<9.8 note).")
        return 1
    print("geo OK: radar ground within 1 m of WGS84, polar disc draws")
    return 0


if __name__ == "__main__":
    sys.exit(main())
