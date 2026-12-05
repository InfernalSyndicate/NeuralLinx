#!/usr/bin/env bash
# NeuralLinx setup: check dependencies, build the NR helper, verify payloads.
#
#   ./setup.sh             check + build (installs nothing; prints the pacman line if something is missing)
#   ./setup.sh --install   also install missing Arch/CachyOS packages with sudo pacman
#   ./setup.sh --desktop   also add NeuralLinx to the application menu
set -uo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"
cd "$HERE"
INSTALL=0; DESKTOP=0
for a in "$@"; do
  case "$a" in
    --install) INSTALL=1 ;;
    --desktop) DESKTOP=1 ;;
    *) echo "unknown option $a"; exit 2 ;;
  esac
done

ok()   { printf '  \e[32mok\e[0m   %s\n' "$*"; }
miss() { printf '  \e[31mmiss\e[0m %s\n' "$*"; }
note() { printf '  \e[33mnote\e[0m %s\n' "$*"; }

missing_pkgs=()
need_pkg() { missing_pkgs+=("$1"); }

echo "== NVIDIA driver"
if [[ -r /proc/driver/nvidia/version ]]; then
  drv="$(grep -oE '[0-9]{3}\.[0-9]+(\.[0-9]+)?' /proc/driver/nvidia/version | head -1)"
  major="${drv%%.*}"
  if [[ "${major:-0}" -ge 610 ]]; then ok "driver $drv"; else miss "driver $drv - NR (feature 18) needs 610 or newer"; fi
else
  miss "NVIDIA proprietary driver not loaded"
fi
if ls /usr/lib/nvidia/wine/nvngx.dll >/dev/null 2>&1; then ok "driver ships the Wine NGX DLL (/usr/lib/nvidia/wine/nvngx.dll)"
else miss "/usr/lib/nvidia/wine/nvngx.dll missing - the driver package must include its Wine NGX files"; fi

echo "== Proton"
PYTHONPATH="$HERE" python3 -m neurallinx protons 2>/dev/null | head -12 || true
if ! PYTHONPATH="$HERE" python3 -c "from neurallinx import proton; import sys; sys.exit(0 if proton.find_builds() else 1)" 2>/dev/null; then
  miss "no Proton build: install proton-cachyos (CachyOS repo) or GE-Proton"
  need_pkg proton-cachyos
fi

echo "== build tools"
if command -v x86_64-w64-mingw32-g++ >/dev/null; then ok "mingw-w64 g++"; else miss "mingw-w64 g++"; need_pkg mingw-w64-gcc; fi

echo "== Python and GUI/capture libraries"
check_py() {  # module  package
  if python3 -c "import $1" >/dev/null 2>&1; then ok "python: $1"; else miss "python: $1"; need_pkg "$2"; fi
}
check_gi() {  # namespace version package
  if python3 -c "import gi; gi.require_version('$1','$2'); from gi.repository import $1" >/dev/null 2>&1; then ok "gi: $1 $2"
  else miss "gi: $1 $2"; need_pkg "$3"; fi
}
check_py numpy python-numpy
check_py gi python-gobject
check_py cairo python-cairo
check_gi Gtk 4.0 gtk4
check_gi Gst 1.0 gstreamer
check_gi GstVideo 1.0 gst-plugins-base
if ls /usr/lib/libgtk4-layer-shell.so* >/dev/null 2>&1 && python3 -c "import gi; gi.require_version('Gtk4LayerShell','1.0')" >/dev/null 2>&1; then
  ok "gtk4-layer-shell"
else miss "gtk4-layer-shell (the click-through overlay)"; need_pkg gtk4-layer-shell; fi
if command -v gst-inspect-1.0 >/dev/null && gst-inspect-1.0 pipewiresrc >/dev/null 2>&1; then ok "gstreamer pipewiresrc"
else miss "gstreamer pipewiresrc"; need_pkg gst-plugin-pipewire; fi
if python3 -c "import cv2" >/dev/null 2>&1; then ok "OpenCV (motion guides)"; else note "OpenCV missing: NR runs without motion guides (optional: python-opencv)"; need_pkg python-opencv; fi
command -v umu-run >/dev/null && ok "umu-run (optional launcher)" || note "umu-launcher not installed (optional)"

if ((${#missing_pkgs[@]})); then
  # unique, keep order
  mapfile -t uniq < <(printf '%s\n' "${missing_pkgs[@]}" | awk '!s[$0]++')
  echo
  echo "Missing packages: ${uniq[*]}"
  if ((INSTALL)); then
    sudo pacman -S --needed "${uniq[@]}" || { echo "pacman failed"; exit 1; }
  else
    echo "Install with:  sudo pacman -S --needed ${uniq[*]}     (or run ./setup.sh --install)"
  fi
fi

echo "== helper"
if command -v x86_64-w64-mingw32-g++ >/dev/null; then
  if bash helper/build.sh; then ok "helper/build/nlx_nr.exe"; else miss "helper build failed (see above)"; exit 1; fi
else
  miss "helper not built (mingw-w64-gcc missing)"
fi

echo "== NR runtime"
if ls payload/nr/*/nvngx_dlssnr.dll >/dev/null 2>&1; then
  for f in payload/nr/*/nvngx_dlssnr.dll; do ok "runtime: $(basename "$(dirname "$f")")"; done
  if [[ -f payload/SHA256SUMS ]]; then
    if (cd payload && sha256sum -c --quiet --ignore-missing SHA256SUMS); then ok "payload checksums"
    else miss "payload checksum mismatch"; fi
  fi
else
  miss "no NR runtime yet. NVIDIA's DLL is not part of NeuralLinx; you supply one from a game you own."
  echo "         Looking for one already on this machine ..."
  if bash scripts/find-runtime.sh; then
    ok "imported an NR runtime (see above)"
  else
    note "none found automatically. Options:"
    echo "         - import by hand:  bash scripts/import-runtime.sh \"/path/to/Game/.../nvngx_dlssnr.dll\""
    echo "         - drop one in:     ~/.local/share/neurallinx/runtime-dropin/nvngx_dlssnr.dll, then re-run setup"
    echo "         - which games ship it, and the risks:  docs/DLSS5-GAMES.md"
  fi
fi

chmod +x neurallinx.sh scripts/*.sh 2>/dev/null
if ((DESKTOP)); then
  apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
  mkdir -p "$apps"
  for d in assets/icons/hicolor/*/; do
    sz="$(basename "$d")"
    mkdir -p "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/$sz/apps"
    cp "$d/apps/io.github.neurallinx.NeuralLinx.png" "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/$sz/apps/"
  done
  cat > "$apps/io.github.neurallinx.NeuralLinx.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=NeuralLinx
Comment=DLSS neural rendering over your games
Exec="$HERE/neurallinx.sh" run
Path=$HERE
Icon=io.github.neurallinx.NeuralLinx
StartupWMClass=io.github.neurallinx.NeuralLinx
Terminal=false
Categories=Game;Graphics;
Actions=toggle;

[Desktop Action toggle]
Name=Toggle neural rendering
Exec="$HERE/neurallinx.sh" toggle
DESK
  rm -f "$apps/neurallinx.desktop"
  ok "added to the application menu ($apps/io.github.neurallinx.NeuralLinx.desktop)"
fi

echo
echo "Next:  ./neurallinx.sh selftest      (tests both NR runtimes under Proton; ~1 min the first time)"
