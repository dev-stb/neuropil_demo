#!/usr/bin/env bash
# Build the vendored neuropil C library and its Python (CFFI) bindings.
set -euo pipefail

HERE="$(cd "$(dirname "${BASH_SOURCE[0]}")/.." && pwd)"
NP="$HERE/vendor/neuropil"
BUILD_TYPE="${NP_BUILD_TYPE:-Debug}"   # Debug avoids -DNDEBUG; neuropil relies on assert() side effects in places

echo ">> configuring neuropil ($BUILD_TYPE)"
env -u LD_LIBRARY_PATH cmake -S "$NP" -B "$NP/build" -G Ninja \
  -DCMAKE_BUILD_TYPE="$BUILD_TYPE" \
  -DCMAKE_C_FLAGS="-Wno-incompatible-pointer-types -Wno-error"

echo ">> building libneuropil"
env -u LD_LIBRARY_PATH cmake --build "$NP/build" --target neuropil

echo ">> building python CFFI binding"
(
  cd "$NP/bindings/python_cffi"
  rm -f _neuropil*.so
  LD_LIBRARY_PATH="$NP/build" python3 neuropil_build.py
)

echo ">> done. libneuropil: $NP/build/libneuropil.so"
echo ">> python binding:  $NP/bindings/python_cffi/_neuropil*.so"
