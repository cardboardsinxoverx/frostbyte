#!/usr/bin/env python3
"""Cut a real Level II volume down to the test fixture engine/test_nexrad_l2
reads (engine/testdata/nexrad_l2_trim.ar2).

Kept: the volume header, the metadata record (so the VCP plan is the real
one, every cut listed), and one azimuth sector of the first two cuts -- the
0.5 deg surveillance cut (REF + dual-pol) and the Doppler cut (VEL/SW) --
each re-packed as one bzip2 record, with the sector's first radial marked
the start of the cut and its last the end. The sector is the one with the
most echo over 20 dBZ, so a KDP and a threshold have something to cut.

    .venv-1/bin/python3 scripts/trim_l2_fixture.py <volume> [out] [--deg 30]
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
import argparse
import bz2
import os

import numpy as np

import nexrad_l2 as L


def _cut_messages(data, idx, el):
    msgs = []
    for ri in idx["cuts"][str(el)]["recs"]:
        off, clen = idx["records"][ri]
        raw = bz2.decompress(data[off + 4:off + 4 + clen])
        for q, nb, typ in L._messages(raw):
            if typ == 31 and raw[q + L.CTM + L.MSG_HDR + 22] == el:
                msgs.append(bytearray(raw[q:q + nb]))
    return msgs


def _az(msg):
    import struct
    return struct.unpack_from(">f", msg, L.CTM + L.MSG_HDR + 12)[0]


def _record(msgs, first_status, last_status):
    msgs[0][L.CTM + L.MSG_HDR + 21] = first_status
    msgs[-1][L.CTM + L.MSG_HDR + 21] = last_status
    blob = bz2.compress(b"".join(bytes(m) for m in msgs), 9)
    return len(blob).to_bytes(4, "big", signed=True) + blob


def main():
    p = argparse.ArgumentParser()
    p.add_argument("volume")
    p.add_argument("out", nargs="?", default=os.path.join(
        _fb_root, "engine", "testdata", "nexrad_l2_trim.ar2"))
    p.add_argument("--deg", type=float, default=30.0)
    a = p.parse_args()
    vol = L.Volume(path=a.volume)
    idx = vol.index()
    with open(a.volume, "rb") as f:
        data = f.read()
    ref = vol.read_cut(1, "REF", idx)
    v = ref.values()
    step = int(round(a.deg / ref.az_spacing))
    score = [np.nansum(v[k:k + step] >= 20.0) for k in range(0, v.shape[0], step)]
    lo = float(np.argmax(score) * a.deg)
    print(f"sector {lo:g}-{lo + a.deg:g} deg, {max(score)} gates >= 20 dBZ")

    def sector(msgs):
        return [m for m in msgs if lo <= _az(m) < lo + a.deg]
    s1 = sector(_cut_messages(data, idx, 1))
    s2 = sector(_cut_messages(data, idx, 2))
    off0, clen0 = idx["records"][0]
    out = (data[:L.VOL_HDR] + data[off0:off0 + 4 + clen0]
           + _record(s1, 3, 2)            # start of volume ... end of cut
           + _record(s2, 0, 4))           # start of cut ... end of volume
    os.makedirs(os.path.dirname(a.out), exist_ok=True)
    with open(a.out, "wb") as f:
        f.write(out)
    print(f"{a.out}: {len(out) / 1e3:.0f} kB, {len(s1)} + {len(s2)} radials")


if __name__ == "__main__":
    main()
