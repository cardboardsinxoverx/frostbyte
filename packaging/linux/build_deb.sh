#!/usr/bin/env bash
# ============================================================================
# Assemble the FrostByte Linux .deb from a conda-packed env + the staged app.
#
#   packaging/linux/build_deb.sh <env.tar.gz> <app-stage-dir> [out-dir]
#
# Layout produced (installs under /opt/frostbyte):
#   /opt/frostbyte/env    the conda-packed environment (conda-unpack runs in postinst)
#   /opt/frostbyte/app    the app source + assets (git archive)
#   /opt/frostbyte/frostbyte   launcher
#   /usr/bin/frostbyte         -> launcher (CLI)
#   /usr/share/applications/frostbyte.desktop   menu entry
# ============================================================================
set -euo pipefail

ENV_TARBALL="${1:?usage: build_deb.sh <env.tar.gz> <app-stage-dir> [out-dir]}"
APP_STAGE="${2:?app stage dir required}"
OUTDIR="${3:-$PWD}"

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"       # packaging/linux
REPO="$(cd "$HERE/../.." && pwd)"

# The version comes from VERSION at the repo root -- the single source every
# consumer derives from (see fb_version.py). `control` ships an @VERSION@
# placeholder rather than a number, so a stale version cannot be packaged: the
# substitution below is the only thing that ever fills it in.
VERSION="$(tr -d '[:space:]' < "$REPO/VERSION")"
[ -n "$VERSION" ] || { echo "ERROR: $REPO/VERSION is empty or missing" >&2; exit 1; }

WORK="$(mktemp -d)"
ROOT="$WORK/frostbyte_${VERSION}_amd64"
mkdir -p "$ROOT/opt/frostbyte/env" "$ROOT/opt/frostbyte/app" \
         "$ROOT/usr/share/applications" "$ROOT/usr/bin" "$ROOT/DEBIAN"

echo "[1/4] unpacking env into the package tree..."
tar -xzf "$ENV_TARBALL" -C "$ROOT/opt/frostbyte/env"

echo "[2/4] copying app + launcher + license..."
cp -a "$APP_STAGE/." "$ROOT/opt/frostbyte/app/"
install -m0755 "$HERE/frostbyte" "$ROOT/opt/frostbyte/frostbyte"
[ -f "$REPO/LICENSE.txt" ] && cp "$REPO/LICENSE.txt" "$ROOT/opt/frostbyte/LICENSE.txt"
ln -sf /opt/frostbyte/frostbyte "$ROOT/usr/bin/frostbyte"
cp "$HERE/frostbyte.desktop" "$ROOT/usr/share/applications/frostbyte.desktop"

echo "[3/4] control + postinst + prerm..."
sed "s/@VERSION@/$VERSION/" "$HERE/control" > "$ROOT/DEBIAN/control"
if grep -q '@VERSION@' "$ROOT/DEBIAN/control"; then
    echo "ERROR: @VERSION@ survived substitution in DEBIAN/control" >&2
    exit 1
fi
install -m0755 "$HERE/postinst" "$ROOT/DEBIAN/postinst"
# postinst byte-compiles the app; prerm removes that bytecode again.
install -m0755 "$HERE/prerm" "$ROOT/DEBIAN/prerm"

echo "[4/4] dpkg-deb --build..."
DEB="$OUTDIR/frostbyte_${VERSION}_amd64.deb"
# xz, not zstd: dpkg only learned to unpack zstd members in 1.21.18 (Debian
# 12), so a zstd .deb fails on Debian 11 with "unknown compression for member
# data.tar.zst" -- and README.md offers the .deb to the whole Debian/Ubuntu
# family. xz has been readable by every dpkg in service for a decade; it
# costs build time, not install compatibility.
dpkg-deb --build --root-owner-group -Zxz "$ROOT" "$DEB"
rm -rf "$WORK"
echo "DONE: $DEB"
