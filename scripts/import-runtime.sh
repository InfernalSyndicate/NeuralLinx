#!/usr/bin/env bash
# Import an NVIDIA NR runtime (nvngx_dlssnr.dll) from a game you own into NeuralLinx.
#
#   bash scripts/import-runtime.sh "/path/to/Game/.../nvngx_dlssnr.dll" [name]
#   bash scripts/import-runtime.sh --allow-unsigned "/path/to/nvngx_dlssnr.dll" [name]
#
# The DLL is copied to payload/nr/<name>/nvngx_dlssnr.dll (name defaults to <version>-<signed|unsigned>).
# NVIDIA's driver only loads runtimes NVIDIA signed, so unsigned files are refused unless you pass
# --allow-unsigned - and even then the driver will almost certainly refuse to load them (0xBAD00000).
#
# The runtime is NVIDIA's proprietary file. It is NEVER part of the NeuralLinx repository;
# you supply it yourself, from a game you own, at your own risk. See docs/DLSS5-GAMES.md.
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"

ALLOW_UNSIGNED=0
args=()
for a in "$@"; do
  case "$a" in
    --allow-unsigned) ALLOW_UNSIGNED=1 ;;
    *) args+=("$a") ;;
  esac
done
set -- "${args[@]:-}"

SRC="${1:-}"
if [[ -z "$SRC" || ! -f "$SRC" ]]; then
  echo "usage: bash scripts/import-runtime.sh [--allow-unsigned] /path/to/nvngx_dlssnr.dll [name]" >&2
  echo "Or let NeuralLinx find one for you:  bash scripts/find-runtime.sh" >&2
  echo "Look in your games' folders, e.g.:   find /path/to/SteamLibrary -iname nvngx_dlssnr.dll" >&2
  exit 2
fi

read -r VERSION SIGNED < <(python3 -I - "$SRC" <<'PY'
import re, struct, sys
d = open(sys.argv[1], "rb").read()
pe = struct.unpack_from("<I", d, 0x3C)[0]
magic = struct.unpack_from("<H", d, pe + 24)[0]
dd = pe + 24 + (96 if magic == 0x10B else 112)
cert_off, cert_size = struct.unpack_from("<II", d, dd + 8 * 4)       # IMAGE_DIRECTORY_ENTRY_SECURITY
signed = bool(cert_size) and 0 < cert_off <= len(d) and b"NVIDIA" in d[cert_off:cert_off + cert_size]
ver = "unknown"
m = re.search("FileVersion".encode("utf-16-le") + rb"\x00\x00(?:\x00\x00)?((?:[0-9., ]\x00){3,30})", d)
if m:
    ver = m.group(1).decode("utf-16-le").strip().replace(",", ".").replace(" ", "")
print(ver, "yes" if signed else "no")
PY
)

if [[ "$SIGNED" == "yes" ]]; then
  SUFFIX="signed"
else
  if ((ALLOW_UNSIGNED)); then
    SUFFIX="unsigned"
    echo "WARNING: $SRC is NOT signed by NVIDIA." >&2
    echo "         The driver's NGX loader will almost certainly refuse it (0xBAD00000 at" >&2
    echo "         CreateFeature). Importing anyway because you passed --allow-unsigned." >&2
  else
    echo "Refused: $SRC is not signed by NVIDIA, so the driver's NGX loader will not load it." >&2
    echo "         A game modded by RenoDX/ReShade replaces the signed DLL with an unsigned one;" >&2
    echo "         the signed original is usually kept in a .renodx-backup folder beside it." >&2
    echo "         To copy this unsigned file in anyway (it will likely fail), add --allow-unsigned." >&2
    exit 1
  fi
fi

NAME="${2:-${VERSION}-${SUFFIX}}"
DST="$HERE/payload/nr/$NAME"
mkdir -p "$DST"
cp "$SRC" "$DST/nvngx_dlssnr.dll"
(cd "$HERE/payload" && find . -name "*.dll" | sort | xargs sha256sum > SHA256SUMS)
echo "Imported NR runtime $VERSION ($SUFFIX) as payload/nr/$NAME"
echo "Next:  ./neurallinx.sh selftest --variant $NAME"
