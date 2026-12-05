#!/usr/bin/env bash
# Build the NeuralLinx NR helper (Windows x64 .exe) with MinGW-w64 on Linux.
#   helper/build.sh          -> helper/build/nlx_nr.exe
#   helper/build.sh clean
# CachyOS/Arch: sudo pacman -S mingw-w64-gcc
set -euo pipefail
cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")"
CXX="${CXX:-x86_64-w64-mingw32-g++}"
if [[ "${1:-}" == "clean" ]]; then rm -rf build; echo "cleaned"; exit 0; fi
command -v "$CXX" >/dev/null || { echo "$CXX not found: sudo pacman -S mingw-w64-gcc" >&2; exit 1; }
mkdir -p build
set -x
"$CXX" -O2 -std=c++17 -Wall -Wno-unknown-pragmas -Wno-missing-field-initializers -Wno-cast-function-type \
  -o build/nlx_nr.exe nlx_nr.cpp \
  -static -static-libgcc -static-libstdc++ -ld3d12 -ldxgi -ldxguid
{ set +x; } 2>/dev/null
echo "built helper/build/nlx_nr.exe"
