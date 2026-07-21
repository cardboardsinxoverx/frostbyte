#!/usr/bin/env bash
set -euo pipefail

# Build script for NOAA CRTM + Python wrapper (best-effort)
# This script attempts to clone and build the CRTM library and then
# install a Python wrapper if available. CRTM is open-source and hosted
# on GitHub by NOAA/EMC (https://github.com/noaa-emc/crtm).

BUILD_DIR="$HOME/crtm_build"
INSTALL_PREFIX="$HOME/local/crtm"
VENV_DIR="$HOME/venvs/frostbyte-crtm"

echo "Creating build directories..."
rm -rf "$BUILD_DIR" && mkdir -p "$BUILD_DIR"
mkdir -p "$INSTALL_PREFIX"

echo "Installing system build dependencies (Debian/Ubuntu)..."
sudo apt update
sudo apt install -y build-essential gfortran cmake git wget pkg-config \
   libnetcdf-dev libnetcdff-dev libhdf5-dev zlib1g-dev python3-dev python3-venv || true

cd "$BUILD_DIR"
if [ ! -d crtm ]; then
    echo "Cloning CRTM repository..."
    git clone https://github.com/noaa-emc/crtm.git
fi
cd crtm

echo "Checking for ecbuild; cloning and building locally if needed..."
if [ ! -d "$BUILD_DIR/ecbuild" ]; then
  git clone https://github.com/ecmwf/ecbuild.git "$BUILD_DIR/ecbuild"
fi
mkdir -p "$BUILD_DIR/ecbuild_build"
cd "$BUILD_DIR/ecbuild_build"
cmake "$BUILD_DIR/ecbuild" -DCMAKE_INSTALL_PREFIX="$BUILD_DIR/ecbuild_install" || true
make -j"$(nproc)" || true
make install || true
echo "ecbuild installed to: $BUILD_DIR/ecbuild_install"
cd "$BUILD_DIR/crtm"

echo "Attempting CRTM build (follow CRTM README if this fails)"
mkdir -p build && cd build
# Some CRTM versions rely on ecbuild checks that expect the project to declare a VERSION.
# If the upstream CMakeLists doesn't include a VERSION, add a safe default so ecbuild
# does not abort the configure step.
CMAKE_LISTS="$BUILD_DIR/crtm/CMakeLists.txt"
if [ -f "$CMAKE_LISTS" ]; then
  # Use a small Python editor to robustly inject a VERSION into project(...)
  python3 - <<PY || true
import re
fn = r"$CMAKE_LISTS"
try:
  s = open(fn).read()
  m = re.search(r'project\s*\([^\)]*\)', s, flags=re.IGNORECASE)
  if m:
    proj = m.group(0)
    if 'VERSION' not in proj:
      # Insert a default VERSION immediately after the opening parenthesis
      newproj = re.sub(r'project\s*\(', 'project( crtm VERSION 1.0.0 ', proj, count=1)
      s = s.replace(proj, newproj, 1)
      open(fn, 'w').write(s)
      print('patched')
except Exception as e:
  print('patch-error', e)
PY
fi
cmake .. -DCMAKE_INSTALL_PREFIX="$INSTALL_PREFIX" \
  -DCMAKE_PREFIX_PATH="$BUILD_DIR/ecbuild_install" \
  -DCMAKE_MODULE_PATH="$BUILD_DIR/ecbuild_install/share/ecbuild/cmake" || true
make -j"$(nproc)" || true
make install || true

echo "CRTM build attempted. Install prefix: $INSTALL_PREFIX"

echo "Creating Python venv and installing helper deps..."
python3 -m venv "$VENV_DIR" || true
source "$VENV_DIR/bin/activate"
python -m pip install --upgrade pip setuptools wheel
python -m pip install numpy xarray netCDF4 cartopy matplotlib metpy || true

# Try installing python wrapper if available via pip (pycrtm or crtm)
echo "Attempting to install Python CRTM wrappers via pip (if available)..."
python -m pip install pycrtm crtm || true

echo "Build script complete. Summary:
 - CRTM install prefix: $INSTALL_PREFIX
 - Python venv: $VENV_DIR

Next steps (example):
  export CRTM_DIR=\"$INSTALL_PREFIX\"
  source $VENV_DIR/bin/activate
  python -c \"import crtm; print('crtm', getattr(crtm,'__version__', 'unknown'))\"

If pip-installing a Python wrapper failed, consult the specific wrapper project (pycrtm) for build instructions.
"

echo "Done."
