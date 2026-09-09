#!/usr/bin/env bash
# ============================================================================
# FrostByte launcher (Linux).
# Installed at <prefix>/bin/frostbyte by the constructor installer. Starts the
# GUI inside an isolated runtime so a user's ~/.local packages can never shadow
# the bundled environment (this exact leak broke tropycal during validation).
# ============================================================================
set -euo pipefail

# <prefix>/bin/frostbyte  ->  BIN=<prefix>/bin , PREFIX=<prefix>
BIN="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
PREFIX="$(dirname "$BIN")"

# App source + assets are shipped under the prefix (see construct.yaml extra_files).
export FROSTBYTE_HOME="${FROSTBYTE_HOME:-$PREFIX/share/frostbyte}"
# See packaging/linux/frostbyte: fb_relaunch restarts through the
# launcher, so the launcher has to say where it is.
export FROSTBYTE_LAUNCHER="$BIN/frostbyte"

# Isolation: ignore ~/.local site-packages (also passed as `python -s` below).
export PYTHONNOUSERSITE=1

# The GUI launches product scripts by RELATIVE name, so it must run with the
# app dir as CWD. fb_paths.py (Task 2) reads FROSTBYTE_HOME for read-only
# assets and sends output/cache to the user's writable data dir.
cd "$FROSTBYTE_HOME"
exec "$PREFIX/bin/python" -s "$FROSTBYTE_HOME/frostbyte_gui.py" "$@"
