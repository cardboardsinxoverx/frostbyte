#!/usr/bin/env bash
set -euo pipefail

# Lightweight installer for Miniforge + RTTOV environment (conda-forge)
# Usage: bash scripts/setup_rttov.sh

INSTALL_DIR="$HOME/miniforge3"
TMP_FILE="/tmp/miniforge.sh"
ARCH="x86_64"

echo "Downloading Miniforge (conda-forge Miniforge3)..."
curl -L -o "$TMP_FILE" "https://github.com/conda-forge/miniforge/releases/latest/download/Miniforge3-Linux-${ARCH}.sh"

echo "Running Miniforge installer to $INSTALL_DIR (non-interactive)..."
bash "$TMP_FILE" -b -p "$INSTALL_DIR"
rm -f "$TMP_FILE"

# Ensure new conda is on PATH for this script
export PATH="$INSTALL_DIR/bin:$PATH"

# Initialize conda shell hooks (best-effort)
if command -v conda >/dev/null 2>&1; then
    conda init bash || true
fi

echo "Updating conda channels and creating environment 'frostbyte-rttov'..."
conda config --set channel_priority strict
conda create -n frostbyte-rttov -c conda-forge python=3.12 rttov pyrttov xarray numpy netcdf4 cartopy matplotlib metpy -y

# Optional: install CRTM alternatives
# conda install -n frostbyte-rttov -c conda-forge crtm pycrtm -y || true

cat <<'EOF'
Done. Next steps:
1) Activate the env:  source "$HOME/miniforge3/bin/activate" && conda activate frostbyte-rttov
2) Test pyRTTOV:  python -c "import pyrttov; print('pyrttov', pyrttov.__version__)"
3) Test the helper: python - <<'PY'
import runpy
m = runpy.run_path('state_maps/rttov_helper.py')
print('rttov helper reports available:', m.get('is_available')())
PY

Notes:
- RTTOV requires channel coefficient files. If the conda `rttov` package doesn't install coefficients, follow the pyrttov docs to download or set RTTOV_DIR.
- If you prefer Miniconda instead of Miniforge, swap the download URL accordingly.
EOF
