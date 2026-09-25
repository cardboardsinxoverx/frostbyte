"""cartopy_userconfig.py -- Natural Earth, safe for several FrostByte processes.

cartopy looks for a top-level module by this name when it is imported and, if
one is importable, hands its config dict to update_config() (see the config
docstring in cartopy/__init__.py). Every FrostByte script runs with the app
folder on sys.path, so every process that imports cartopy -- the launcher and
each lane it starts -- picks this up with no call of its own. A process that
imported cartopy BEFORE putting the app folder on its path (the "state_maps/"
scripts do) gets the same treatment from fb_paths, which applies it late.

WHY IT EXISTS. A fresh install fetches the Natural Earth sets the products
draw (the 10m/50m land, lakes, states, coastline and borders; about 220 MB)
on first use, and on first launch four or five lanes start in the same few
seconds and ask for the same files. cartopy's NEShpDownloader writes the
.shp, then the .dbf, .shx, .prj and .cpg IN PLACE, one after another, and a
second process decides the set is already there by looking for the .shp
alone. A lane arriving mid-write opened a .shp beside a missing or half-
written .dbf/.shx, lost that basemap layer, and fb_softfail swallowed it.

WHAT CHANGES. The same download, written to temporary names and moved into
place with os.replace, the .shp LAST: the file other processes test for only
exists once everything beside it is whole. Two lanes that both download
simply replace one whole set with another. And a Natural Earth folder shipped
beside the app (<app>/cartopy_data, the layout cartopy expects under its data
dir) is used before any download, frozen or not -- the hook sat.py used to
apply only to a PyInstaller build, which FrostByte no longer ships.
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
import io
import os
from pathlib import Path

NE_KEY = ("shapefiles", "natural_earth")
BUNDLED_DIRNAME = "cartopy_data"


def _app_dir():
    return (os.environ.get("FROSTBYTE_HOME")
            or _fb_sources.ROOT)


def update_config(config):
    """cartopy's hook. Safe to call more than once, and after shapereader has
    already registered its own downloader (fb_paths does exactly that)."""
    bundled = os.path.join(_app_dir(), BUNDLED_DIRNAME)
    if (os.path.isdir(bundled)
            and str(config.get("pre_existing_data_dir") or "") in ("", ".")):
        config["pre_existing_data_dir"] = Path(bundled)
    downloaders = config.setdefault("downloaders", {})
    current = downloaders.get(NE_KEY)
    # Only cartopy's stock downloader is replaced: anything else there was
    # put there on purpose by someone.
    if current is None or type(current).__name__ == "NEShpDownloader":
        downloaders[NE_KEY] = AtomicNaturalEarth(current)
    return config


class AtomicNaturalEarth:
    """Stands in for cartopy's NEShpDownloader in config["downloaders"].

    cartopy only calls .path(format_dict) on it (Downloader.from_config ->
    shapereader.natural_earth). The real downloader is built on first use,
    because this object is created inside cartopy's own __init__, before
    cartopy.io.shapereader (and shapely under it) can be imported."""

    def __init__(self, stock=None):
        self._stock = stock
        self._real = None

    def _downloader(self):
        if self._real is None:
            from cartopy.io import shapereader
            stock = (self._stock
                     or shapereader.NEShpDownloader.default_downloader())
            self._real = _atomic_class(shapereader.NEShpDownloader)(
                url_template=stock.url_template,
                target_path_template=stock.target_path_template,
                pre_downloaded_path_template=stock.pre_downloaded_path_template)
        return self._real

    def path(self, format_dict):
        return self._downloader().path(format_dict)

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return getattr(self._downloader(), name)


_ATOMIC = {}


def _atomic_class(base):
    """NEShpDownloader with an acquire_resource that never leaves a partial
    shapefile set where another process can find it."""
    cls = _ATOMIC.get(base)
    if cls is not None:
        return cls

    class AtomicNEShpDownloader(base):
        def acquire_resource(self, target_path, format_dict):
            from zipfile import ZipFile
            target_path = Path(target_path)
            target_path.parent.mkdir(parents=True, exist_ok=True)
            online = self._urlopen(self.url(format_dict))
            try:
                blob = online.read()
            finally:
                online.close()
            staged = []
            try:
                with ZipFile(io.BytesIO(blob), "r") as zf:
                    for member_path in self.zip_file_contents(format_dict):
                        try:
                            member = zf.getinfo(member_path.replace("\\", "/"))
                        except KeyError:
                            # The same rule as cartopy's: these three make a
                            # shapefile, the rest are optional.
                            if member_path.endswith((".shp", ".shx", ".dbf")):
                                raise
                            continue
                        final = target_path.with_suffix(Path(member_path).suffix)
                        tmp = final.with_name(f".{final.name}.{os.getpid()}.part")
                        tmp.write_bytes(zf.read(member))
                        staged.append((tmp, final))
                # The .shp last: it is the file a reader checks for.
                staged.sort(key=lambda tf: tf[1].suffix.lower() == ".shp")
                for tmp, final in staged:
                    try:
                        os.replace(tmp, final)
                    except PermissionError:
                        # Windows will not replace a file another process
                        # has open -- which means that process already has
                        # a whole copy. Keep it.
                        if not final.exists():
                            raise
                        tmp.unlink()
            finally:
                for tmp, _final in staged:
                    try:
                        tmp.unlink()
                    except OSError:
                        pass
            return target_path

    _ATOMIC[base] = AtomicNEShpDownloader
    return AtomicNEShpDownloader
