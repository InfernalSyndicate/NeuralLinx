#!/usr/bin/env bash
# Find an NVIDIA NR runtime (nvngx_dlssnr.dll) already on this machine and import the best one.
#
#   bash scripts/find-runtime.sh                 scan Steam / Heroic / Lutris and a drop-in folder, import the newest SIGNED one
#   bash scripts/find-runtime.sh --list          only list what was found; import nothing
#   bash scripts/find-runtime.sh DIR [DIR ...]    also scan these folders
#
# NeuralLinx ships no NVIDIA DLL. This only ever copies a file you already have, from a
# game you own, into payload/. The driver only loads NVIDIA-signed runtimes, so an unsigned
# copy is reported but never auto-imported.
#
# Drop-in: put a DLL you supply yourself (at your own risk - see docs/DLSS5-GAMES.md) at
#   ~/.local/share/neurallinx/runtime-dropin/nvngx_dlssnr.dll
# and it is picked up here like any other candidate.
set -uo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"

LIST_ONLY=0
EXTRA=()
for a in "$@"; do
  case "$a" in
    --list) LIST_ONLY=1 ;;
    -h|--help) sed -n '2,16p' "$0" | sed 's/^# \{0,1\}//'; exit 0 ;;
    *) EXTRA+=("$a") ;;
  esac
done

# --- where to look -----------------------------------------------------------
roots=()
add_root() { [[ -d "$1" ]] && roots+=("$1"); }

# Steam: read every library path out of libraryfolders.vdf, wherever Steam lives.
for vdf in \
  "$HOME/.steam/steam/steamapps/libraryfolders.vdf" \
  "$HOME/.steam/root/steamapps/libraryfolders.vdf" \
  "$HOME/.local/share/Steam/steamapps/libraryfolders.vdf" \
  "$HOME/.var/app/com.valvesoftware.Steam/.local/share/Steam/steamapps/libraryfolders.vdf"
do
  [[ -r "$vdf" ]] || continue
  while IFS= read -r p; do add_root "$p/steamapps/common"; done \
    < <(grep -oE '"path"[[:space:]]*"[^"]+"' "$vdf" | sed -E 's/.*"path"[[:space:]]*"([^"]+)"/\1/')
done

# Other launchers and common manual spots.
add_root "$HOME/Games"
add_root "$HOME/.local/share/Steam/steamapps/common"
add_root "$HOME/.config/heroic/legendaryConfig"
add_root "$HOME/.var/app/com.heroicgameslauncher.hgl"
add_root "$HOME/.local/share/lutris"
# Drop-in folder for a DLL you supply yourself.
add_root "$HOME/.local/share/neurallinx/runtime-dropin"
# Anything passed on the command line.
for d in "${EXTRA[@]:-}"; do add_root "$d"; done

if ((${#roots[@]} == 0)); then
  echo "No game folders found to scan. Point me at one:" >&2
  echo "  bash scripts/find-runtime.sh /path/to/SteamLibrary" >&2
  exit 3
fi

echo "Scanning ${#roots[@]} location(s) for nvngx_dlssnr.dll (this can take a moment) ..." >&2
# No depth cap: UE games bury the DLL ~10 folders deep, and a signed original kept by a
# RenoDX/ReShade mod lives deeper still inside a .renodx-backup folder. find-by-name is cheap.
mapfile -t hits < <(find "${roots[@]}" -iname nvngx_dlssnr.dll 2>/dev/null | sort -u)
if ((${#hits[@]} == 0)); then
  echo "Found no nvngx_dlssnr.dll in any scanned location." >&2
  echo "This runtime currently ships with very few games (see docs/DLSS5-GAMES.md)." >&2
  exit 4
fi

# --- read version + signature for each hit -----------------------------------
# TSV out: version <tab> yes|no <tab> size <tab> path   (one line per readable DLL)
TSV="$(python3 -I - "${hits[@]}" <<'PY'
import re, struct, sys, os
def info(path):
    try:
        d = open(path, "rb").read()
        pe = struct.unpack_from("<I", d, 0x3C)[0]
        magic = struct.unpack_from("<H", d, pe + 24)[0]
        dd = pe + 24 + (96 if magic == 0x10B else 112)
        off, size = struct.unpack_from("<II", d, dd + 8 * 4)   # SECURITY directory
        signed = bool(size) and 0 < off <= len(d) and b"NVIDIA" in d[off:off+size]
        ver = "0.0.0.0"
        m = re.search("FileVersion".encode("utf-16-le") + rb"\x00\x00(?:\x00\x00)?((?:[0-9., ]\x00){3,30})", d)
        if m:
            ver = m.group(1).decode("utf-16-le").strip().replace(",", ".").replace(" ", "")
        return ver, ("yes" if signed else "no"), str(len(d))
    except Exception:
        return None
for p in sys.argv[1:]:
    r = info(p)
    if r:
        print("\t".join(r) + "\t" + p)
PY
)"

if [[ -z "$TSV" ]]; then
  echo "Found files but could not read any of them as a PE DLL." >&2
  exit 4
fi

echo >&2
echo "Found:" >&2
printf '%s\n' "$TSV" | while IFS=$'\t' read -r ver sig sz path; do
  mb=$(( (sz + 524288) / 1048576 ))
  flag=$([[ "$sig" == yes ]] && echo "signed  " || echo "UNSIGNED")
  printf '  %s  v%-12s %4s MB  %s\n' "$flag" "$ver" "$mb" "$path" >&2
done
echo >&2

# newest SIGNED candidate, by version
BEST="$(printf '%s\n' "$TSV" | awk -F'\t' '$2=="yes"' | sort -t$'\t' -k1,1V | tail -1)"
if [[ -z "$BEST" ]]; then
  echo "None of the copies found are signed by NVIDIA, so none will load under the driver." >&2
  echo "If you still want to try one anyway (it will almost certainly be refused):" >&2
  echo "  bash scripts/import-runtime.sh --allow-unsigned \"<path from the list above>\"" >&2
  exit 5
fi

BEST_VER="$(cut -f1 <<<"$BEST")"
BEST_PATH="$(cut -f4 <<<"$BEST")"
echo "Best signed runtime: v$BEST_VER" >&2
echo "  $BEST_PATH" >&2

if ((LIST_ONLY)); then
  echo "(--list: not importing)" >&2
  exit 0
fi
echo >&2
exec bash "$HERE/scripts/import-runtime.sh" "$BEST_PATH"
