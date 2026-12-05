#!/usr/bin/env bash
# NeuralLinx setup: check dependencies, build the NR helper, verify payloads.
#
#   ./setup.sh             check + build (installs nothing; prints the install line for your distro)
#   ./setup.sh --install   also install missing packages with your distro's package manager
#   ./setup.sh --desktop   also add NeuralLinx to the application menu
#
# Dependency *detection* works on any distro (it imports the modules and probes the commands).
# Package *names* are mapped for pacman, dnf, apt and zypper; on an immutable/atomic distro
# (SteamOS, Bazzite, ChimeraOS) use scripts/distrobox-setup.sh instead. See docs/DISTROS.md.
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
need_pkg() { missing_pkgs+=("$1"); }   # argument is a logical key, resolved to a package below

# detect the package manager and how it installs
PM=""; INSTALL_CMD=""
if   command -v pacman >/dev/null; then PM=pacman; INSTALL_CMD="sudo pacman -S --needed"
elif command -v dnf    >/dev/null; then PM=dnf;    INSTALL_CMD="sudo dnf install -y"
elif command -v apt    >/dev/null; then PM=apt;    INSTALL_CMD="sudo apt install -y"
elif command -v zypper >/dev/null; then PM=zypper; INSTALL_CMD="sudo zypper install -y"
fi

pkgname() {  # logical-key -> package name(s) for $PM; empty = no single package on this distro
  case "$PM:$1" in
    pacman:proton) echo proton-cachyos ;;
    pacman:mingw) echo mingw-w64-gcc ;;
    pacman:numpy) echo python-numpy ;;
    pacman:pygobject) echo python-gobject ;;
    pacman:pycairo) echo python-cairo ;;
    pacman:gtk4) echo gtk4 ;;
    pacman:gstreamer) echo gstreamer ;;
    pacman:gst-base) echo gst-plugins-base ;;
    pacman:layer-shell) echo gtk4-layer-shell ;;
    pacman:pipewire-gst) echo gst-plugin-pipewire ;;
    pacman:opencv) echo python-opencv ;;

    dnf:mingw) echo mingw64-gcc-c++ ;;
    dnf:numpy) echo python3-numpy ;;
    dnf:pygobject) echo python3-gobject ;;
    dnf:pycairo) echo python3-cairo ;;
    dnf:gtk4) echo gtk4 ;;
    dnf:gstreamer) echo gstreamer1 ;;
    dnf:gst-base) echo gstreamer1-plugins-base ;;
    dnf:layer-shell) echo gtk4-layer-shell ;;
    dnf:pipewire-gst) echo gstreamer1-plugin-pipewire ;;
    dnf:opencv) echo python3-opencv ;;

    apt:mingw) echo g++-mingw-w64-x86-64 ;;
    apt:numpy) echo python3-numpy ;;
    apt:pygobject) echo python3-gi ;;
    apt:pycairo) echo python3-gi-cairo ;;
    apt:gtk4) echo "gir1.2-gtk-4.0 libgtk-4-1" ;;
    apt:gstreamer) echo "python3-gst-1.0 gstreamer1.0-tools" ;;
    apt:gst-base) echo "gstreamer1.0-plugins-base gir1.2-gst-plugins-base-1.0" ;;
    apt:layer-shell) echo "gir1.2-gtk4layershell-1.0 libgtk4-layer-shell0" ;;
    apt:pipewire-gst) echo gstreamer1.0-pipewire ;;
    apt:opencv) echo python3-opencv ;;

    zypper:mingw) echo mingw64-cross-gcc-c++ ;;
    zypper:numpy) echo python3-numpy ;;
    zypper:pygobject) echo python3-gobject ;;
    zypper:pycairo) echo python3-cairo ;;
    zypper:gtk4) echo gtk4-tools ;;
    zypper:gstreamer) echo gstreamer ;;
    zypper:gst-base) echo gstreamer-plugins-base ;;
    zypper:layer-shell) echo gtk4-layer-shell ;;
    zypper:pipewire-gst) echo gstreamer-plugin-pipewire ;;
    zypper:opencv) echo python3-opencv ;;
    *) echo "" ;;
  esac
}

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
  miss "no Proton build: install proton-cachyos (CachyOS), GE-Proton, or use Steam's bundled Proton"
  need_pkg proton
fi

echo "== build tools"
if command -v x86_64-w64-mingw32-g++ >/dev/null; then ok "mingw-w64 g++"; else miss "mingw-w64 g++"; need_pkg mingw; fi

echo "== Python and GUI/capture libraries"
check_py() {  # module  package
  if python3 -c "import $1" >/dev/null 2>&1; then ok "python: $1"; else miss "python: $1"; need_pkg "$2"; fi
}
check_gi() {  # namespace version package
  if python3 -c "import gi; gi.require_version('$1','$2'); from gi.repository import $1" >/dev/null 2>&1; then ok "gi: $1 $2"
  else miss "gi: $1 $2"; need_pkg "$3"; fi
}
check_py numpy numpy
check_py gi pygobject
check_py cairo pycairo
check_gi Gtk 4.0 gtk4
check_gi Gst 1.0 gstreamer
check_gi GstVideo 1.0 gst-base
if ls /usr/lib/libgtk4-layer-shell.so* /usr/lib64/libgtk4-layer-shell.so* /usr/lib/*/libgtk4-layer-shell.so* >/dev/null 2>&1 && python3 -c "import gi; gi.require_version('Gtk4LayerShell','1.0')" >/dev/null 2>&1; then
  ok "gtk4-layer-shell"
else miss "gtk4-layer-shell (the click-through overlay)"; need_pkg layer-shell; fi
if command -v gst-inspect-1.0 >/dev/null && gst-inspect-1.0 pipewiresrc >/dev/null 2>&1; then ok "gstreamer pipewiresrc"
else miss "gstreamer pipewiresrc"; need_pkg pipewire-gst; fi
if python3 -c "import cv2" >/dev/null 2>&1; then ok "OpenCV (motion guides)"; else note "OpenCV missing: NR runs without motion guides (optional)"; need_pkg opencv; fi
command -v umu-run >/dev/null && ok "umu-run (optional launcher)" || note "umu-launcher not installed (optional)"

if ((${#missing_pkgs[@]})); then
  mapfile -t uniqkeys < <(printf '%s\n' "${missing_pkgs[@]}" | awk '!s[$0]++')
  names=(); unmapped=()
  for k in "${uniqkeys[@]}"; do
    n="$(pkgname "$k")"
    if [[ -n "$n" ]]; then names+=($n); else unmapped+=("$k"); fi
  done
  echo
  if [[ -z "$PM" ]]; then
    echo "Missing: ${uniqkeys[*]}"
    note "No supported package manager found. Install the equivalents with your distro's tools,"
    echo "       or, on an immutable distro, use scripts/distrobox-setup.sh (see docs/DISTROS.md)."
  else
    ((${#names[@]}))    && echo "Missing packages ($PM): ${names[*]}"
    ((${#unmapped[@]})) && echo "Also needed (no standard $PM package): ${unmapped[*]}  - e.g. Proton: use GE-Proton or Steam's bundled Proton"
    if ((INSTALL)) && ((${#names[@]})); then
      [[ "$PM" == pacman ]] || echo "Note: package names on $PM are best-effort and vary by version; if one isn't found, search your repos."
      $INSTALL_CMD ${names[*]} || echo "install failed - install the packages above manually, then re-run"
    elif ((${#names[@]})); then
      echo "Install with:  $INSTALL_CMD ${names[*]}     (or run ./setup.sh --install)"
      [[ "$PM" == pacman ]] || echo "(names on $PM are best-effort and may differ by version)"
    fi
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
