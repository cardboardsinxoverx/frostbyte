#!/usr/bin/env bash
set -euo pipefail

# Build script for RTTOV + pyRTTOV from source
# IMPORTANT: You must manually download the RTTOV library source tarball and
# the RTTOV coefficient tarball from EUMETSAT (registration required) and
# place them in "$HOME/downloads/rttov/" before running this script.
#
# Expected files (examples):
#  - $HOME/downloads/rttov/rttov-<VERSION>.tar.gz
#  - $HOME/downloads/rttov/rtcoef_pub-vxx.tar.gz   (coefficient tarball)
#  - $HOME/downloads/rttov/pyrttov-<VERSION>.tar.gz (optional Python wrapper source)
#
# This script attempts a best-effort build. RTTOV packages vary across
# distributions; consult the RTTOV README shipped in the tarball if these
# generic steps don't match your version.

DOWNLOAD_DIR="$HOME/downloads/rttov"
INSTALL_PREFIX="$HOME/local/rttov"
VENV_DIR="$HOME/venvs/frostbyte-rttov"

mkdir -p "$DOWNLOAD_DIR"
mkdir -p "$INSTALL_PREFIX"

echo "1) Installing system build dependencies (apt-based)..."
sudo apt update
sudo apt install -y build-essential gfortran cmake wget unzip pkg-config \ 
    libnetcdf-dev libnetcdff-dev libhdf5-dev zlib1g-dev python3-dev python3-venv || true

echo "2) Locate RTTOV tarball in $DOWNLOAD_DIR"
RTTOV_TGZ=$(ls "$DOWNLOAD_DIR" | grep -Ei "rttov.*\.tar\.gz" | head -n1 || true)
COEFF_TGZ=$(ls "$DOWNLOAD_DIR" | grep -Ei "rtcoef.*\.tar\.gz|coeff.*\.tar\.gz" | head -n1 || true)
PYRTTOV_TGZ=$(ls "$DOWNLOAD_DIR" | grep -Ei "pyrttov.*\.tar\.gz" | head -n1 || true)

if [ -z "$RTTOV_TGZ" ]; then
    echo "ERROR: RTTOV tarball not found in $DOWNLOAD_DIR"
    echo "Please download RTTOV source from EUMETSAT and place it in $DOWNLOAD_DIR"
    exit 1
fi

RTTOV_DIRNAME=$(tar -tf "$DOWNLOAD_DIR/$RTTOV_TGZ" | head -n1 | cut -f1 -d"/")
echo "Found RTTOV tarball: $RTTOV_TGZ -> will extract to $RTTOV_DIRNAME"

BUILD_DIR="$HOME/rttov_build"
rm -rf "$BUILD_DIR" && mkdir -p "$BUILD_DIR"
cd "$BUILD_DIR"

echo "Extracting RTTOV..."
tar xzf "$DOWNLOAD_DIR/$RTTOV_TGZ"
cd "$RTTOV_DIRNAME" || { echo "Cannot find extracted RTTOV dir"; exit 1; }

echo "Attempting RTTOV build (best-effort). Follow RTTOV README if this fails."

# Try common build patterns
if [ -f ./configure ]; then
    echo "Running ./configure --prefix=$INSTALL_PREFIX"
    ./configure --prefix="$INSTALL_PREFIX" || true
    make -j"$(nproc)" || true
    make install || true
elif [ -f CMakeLists.txt ]; then
    mkdir -p build && cd build
    cmake .. -DCMAKE_INSTALL_PREFIX="$INSTALL_PREFIX" || true
    make -j"$(nproc)" || true
    make install || true
elif [ -f Makefile ]; then
    echo "Running make"
    make -j"$(nproc)" || true
    # Attempt to find built libs and install to prefix
    mkdir -p "$INSTALL_PREFIX/lib" "$INSTALL_PREFIX/include"
    # This is heuristic; consult RTTOV docs if you need a different layout
    cp -r lib/* "$INSTALL_PREFIX/lib/" 2>/dev/null || true
    cp -r include/* "$INSTALL_PREFIX/include/" 2>/dev/null || true
else
    echo "No recognized build script (configure/CMakeLists/Makefile) found. Check RTTOV README for build instructions." 
fi

echo "RTTOV install attempted. Please verify the library was installed to: $INSTALL_PREFIX"
echo "If install succeeded, set RTTOV_DIR to this path (export RTTOV_DIR=\"$INSTALL_PREFIX\")"

if [ -n "$COEFF_TGZ" ]; then
    echo "Extracting coefficient tarball: $COEFF_TGZ"
    mkdir -p "$HOME/rttov_coeffs"
    tar xzf "$DOWNLOAD_DIR/$COEFF_TGZ" -C "$HOME/rttov_coeffs" || true
    echo "Extracted coefficients to $HOME/rttov_coeffs. Set RTTOV_COEFF_DIR to this directory."
else
    echo "No coefficient tarball found in $DOWNLOAD_DIR. You must download the RTTOV coefficient files from EUMETSAT and place them in $DOWNLOAD_DIR." 
fi

echo "Creating Python venv and installing helper deps..."
python3 -m venv "$VENV_DIR" || true
source "$VENV_DIR/bin/activate"
python -m pip install --upgrade pip setuptools wheel
python -m pip install xarray numpy netCDF4 cartopy matplotlib metpy || true

if [ -n "$PYRTTOV_TGZ" ]; then
    echo "Installing pyrttov from source tarball: $PYRTTOV_TGZ"
    python -m pip install "$DOWNLOAD_DIR/$PYRTTOV_TGZ" || true
else
    echo "No pyrttov tarball found in $DOWNLOAD_DIR. If a pyrttov source exists, place it there (pyrttov-<ver>.tar.gz) and re-run this script to pip-install it into the venv."
    echo "Alternatively, install a pyRTTOV wheel or follow pyrttov's GitHub install instructions."
fi

echo "Build script complete. Summary:
 - RTTOV install prefix: $INSTALL_PREFIX
 - Coefficients dir (if installed): $HOME/rttov_coeffs
 - Python venv: $VENV_DIR

Next steps (example):
  export RTTOV_DIR=\"$INSTALL_PREFIX\"
  export RTTOV_COEFF_DIR=\"$HOME/rttov_coeffs\"
  source $VENV_DIR/bin/activate
  python -c "import pyrttov; print('pyrttov loaded', getattr(pyrttov,'__version__', 'unknown'))"

If the RTTOV build failed, consult the RTTOV README included in the tarball for the proper build steps and vendor-specific flags.
"

echo "Done."
