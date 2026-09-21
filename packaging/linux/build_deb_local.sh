#!/usr/bin/env bash
# ============================================================================
# Build the FrostByte Linux .deb LOCALLY (no GitHub Actions minutes).
#
# Mirrors .github/workflows/build-linux.yml step-for-step:
#   1. create/reuse a conda env `fb` from environment.yml
#   2. add the vendored wheels + conda-pack
#   3. conda-pack the env -> fb-env.tar.gz
#   4. git archive HEAD -> stage/   (this is what ships seed/globe/, the
#      prebuilt globe pages a first launch opens on -- see
#      packaging/make_seed_globes.py)
#   5. packaging/linux/build_deb.sh -> dist/frostbyte_<version>_amd64.deb
#   6. packaging/make_app_update.py -> dist/frostbyte-app-<version>.* (the
#      signed app update; needs the release key, skipped with a note without it)
#
# Requires micromamba (or conda/mamba). If none is found it prints the one-line
# micromamba install and exits. The first run creates the env (a few GB, a few
# minutes); later runs reuse it and are fast. Pass --recreate to rebuild the env.
#
# USAGE (from anywhere):
#   packaging/linux/build_deb_local.sh [--recreate]
# ============================================================================
set -euo pipefail

# CRITICAL: keep ~/.local out of every python/pip below. With user site
# visible, pip reports env-missing packages as "already satisfied" (it can see
# the dev box's ~/.local copy) and silently skips installing them INTO the env
# -- the exact airportsdata gap that shipped in the 0.2.9 .deb.
export PYTHONNOUSERSITE=1

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"      # packaging/linux
REPO="$(cd "$HERE/../.." && pwd)"
cd "$REPO"

ENV_NAME="fb"
RECREATE=0
[ "${1:-}" = "--recreate" ] && RECREATE=1

# --- pick a conda front-end (micromamba preferred, then mamba/conda) ---------
if command -v micromamba >/dev/null 2>&1; then
    CONDA=micromamba
elif command -v mamba >/dev/null 2>&1; then
    CONDA=mamba
elif command -v conda >/dev/null 2>&1; then
    CONDA=conda
else
    cat >&2 <<'EOF'
[!] No conda front-end found. The .deb bundles a conda-packed environment, so
    you need micromamba (a single static binary). Install it once with:

      "${SHELL}" <(curl -Ls https://micro.mamba.pm/install.sh)

    (accept the defaults; open a new shell afterward), then re-run this script.
    Docs: https://mamba.readthedocs.io/en/latest/installation/micromamba-installation.html
EOF
    exit 1
fi
echo "[*] using conda front-end: $CONDA"

run() {   # run a command inside the fb env, front-end-agnostic
    if [ "$CONDA" = micromamba ]; then micromamba run -n "$ENV_NAME" "$@"
    else "$CONDA" run -n "$ENV_NAME" "$@"; fi
}
env_exists() {
    if [ "$CONDA" = micromamba ]; then micromamba env list 2>/dev/null | grep -qE "[/ ]$ENV_NAME( |$|/)"
    else "$CONDA" env list 2>/dev/null | grep -qE "[/ ]$ENV_NAME( |$|/)"; fi
}

# --- 1. env from environment.yml --------------------------------------------
if [ "$RECREATE" = 1 ] && env_exists; then
    echo "[*] --recreate: removing existing '$ENV_NAME' env..."
    "$CONDA" env remove -n "$ENV_NAME" -y 2>/dev/null || "$CONDA" remove -n "$ENV_NAME" --all -y
fi
if env_exists; then
    # Do NOT blindly reuse: a stale env silently ships broken products (the
    # 2026-07 .deb was missing airportsdata/qrcode this way). Sync it to the
    # current environment.yml -- still fast when nothing changed.
    echo "[1/6] syncing existing '$ENV_NAME' env to environment.yml (pass --recreate for a clean rebuild)..."
    if [ "$CONDA" = micromamba ]; then
        micromamba install -y -n "$ENV_NAME" -f environment.yml
    else
        "$CONDA" env update -n "$ENV_NAME" -f environment.yml
    fi
    # The conda front-ends can skip the yml's pip: section on an existing env.
    PIP_REQS="$(run python packaging/env_pip_list.py)"
    if [ -n "$PIP_REQS" ]; then
        run python -s -m pip install -q $PIP_REQS
    fi
else
    echo "[1/6] creating '$ENV_NAME' env from environment.yml (one-time, a few GB)..."
    if [ "$CONDA" = conda ]; then
        conda env create -n "$ENV_NAME" -f environment.yml
    else
        "$CONDA" create -y -n "$ENV_NAME" -f environment.yml
    fi
fi

# --- 2. vendored wheels + conda-pack ----------------------------------------
echo "[2/6] adding conda-pack + vendored wheels..."
if [ "$CONDA" = conda ]; then conda install -n "$ENV_NAME" -y conda-pack
else "$CONDA" install -n "$ENV_NAME" -y conda-pack; fi
if compgen -G "packaging/wheels/*.whl" >/dev/null; then
    run python -s -m pip install --no-deps packaging/wheels/*.whl
fi
# QtWebEngine BINDINGS: --no-deps is load-bearing (with deps this wheel pulls
# the whole pip PyQt6-Qt6 stack over the conda Qt). See environment.yml.
run python -s -m pip install -q --no-deps -r packaging/webengine-requirements.txt
# Fail fast if the bindings can't load. The GUI's import is guarded (it falls
# back to the browser), so check_env_imports can NOT catch a broken WebEngine
# -- this explicit import is the only gate (caught missing qt6-positioning).
run python -s -c "import PyQt6.QtWebEngineWidgets" \
    || { echo "[!] PyQt6.QtWebEngineWidgets failed to import in the env"; exit 1; }
# Fail fast if any product script imports something this env doesn't have --
# far better than shipping a "package missing from the environment" dialog.
run python -s packaging/check_env_imports.py

# --- 3. conda-pack ----------------------------------------------------------
echo "[3/6] packing the environment -> fb-env.tar.gz ..."
PREFIX="$(run python -c 'import sys; print(sys.prefix)')"
run conda-pack -p "$PREFIX" -o fb-env.tar.gz --format tar.gz \
    --ignore-missing-files --n-threads -1 --force

# --- 4. stage the app (git archive, same as CI) -----------------------------
echo "[4/6] staging the app (git archive HEAD)..."
rm -rf stage && mkdir -p stage dist
rm -f dist/frostbyte_*_amd64.deb        # clear old versions so the wildcard is unambiguous
git archive HEAD | tar -x -C stage

# --- 5. assemble the .deb ---------------------------------------------------
echo "[5/6] building the .deb..."
bash packaging/linux/build_deb.sh fb-env.tar.gz stage dist

# --- 6. the app update (fb_appupdate) ---------------------------------------
# Built from the SAME stage/ the .deb was just packed from, so an install that
# updates in the app ends up byte-for-byte where a fresh install of this .deb
# starts. Needs the release signing key, which is never in the repo; without
# it this step says so and the .deb above is still complete -- that release
# then reaches existing installs as an installer instead. It also reads the
# last few releases' manifests from frostbyte-releases, to build the small
# delta packs an install already on one of them downloads.
echo "[6/6] building the app update (signed manifest + packs)..."
rm -f dist/frostbyte-app-*
run python -s packaging/make_app_update.py build --stage stage --out dist \
    || echo "[!] no app update built (see above) -- the .deb is fine; this release will offer the installer"

echo
echo "[✓] done. Installer(s):"
ls -1 dist/frostbyte_*_amd64.deb
ls -1 dist/frostbyte-app-* 2>/dev/null || true
echo "    install with:  sudo dpkg -i dist/frostbyte_*_amd64.deb"
