#!/usr/bin/env bash
# Set up NeuralLinx inside an Arch distrobox, for immutable / atomic distros
# (SteamOS, Bazzite, ChimeraOS, Fedora Silverblue/Kinoite ...) where you can't
# install build tools and libraries onto the base system.
#
#   bash scripts/distrobox-setup.sh
#
# This creates (once) an Arch container with NVIDIA passthrough, installs the
# dependencies and builds the helper inside it, then adds a host menu entry that
# launches NeuralLinx inside the container. Your home folder, GPU, PipeWire and the
# desktop portal are shared with the container, so capture and the overlay use the
# real session. Proton is found via your shared Steam install. See docs/DISTROS.md.
#
# This targets a normal desktop session. Steam "Game Mode" (the gamescope session)
# is a different, not-yet-implemented path - see docs/FORKING.md.
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
BOX="${NEURALLINX_BOX:-neurallinx}"
IMG="${NEURALLINX_BOX_IMAGE:-docker.io/library/archlinux:latest}"

if ! command -v distrobox >/dev/null; then
  echo "distrobox not found." >&2
  echo "On Bazzite/SteamOS/ChimeraOS it is preinstalled. Elsewhere install 'distrobox' (and podman)." >&2
  exit 1
fi

if ! distrobox list 2>/dev/null | awk '{print $3}' | grep -qx "$BOX"; then
  echo "== creating distrobox '$BOX' (Arch, NVIDIA passthrough)"
  distrobox create --name "$BOX" --image "$IMG" --nvidia --yes
else
  echo "== reusing existing distrobox '$BOX'"
fi

echo "== installing dependencies and building the helper inside '$BOX'"
distrobox enter "$BOX" -- bash -lc "
  set -e
  sudo pacman -Sy --needed --noconfirm \
    mingw-w64-gcc gtk4 gtk4-layer-shell gstreamer gst-plugins-base gst-plugin-pipewire \
    python-gobject python-cairo python-numpy python-opencv
  cd '$HERE'
  bash helper/build.sh
"

echo "== adding a host menu entry that launches NeuralLinx inside '$BOX'"
apps="${XDG_DATA_HOME:-$HOME/.local/share}/applications"
mkdir -p "$apps"
for d in "$HERE"/assets/icons/hicolor/*/; do
  sz="$(basename "$d")"
  mkdir -p "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/$sz/apps"
  cp "$d/apps/io.github.neurallinx.NeuralLinx.png" \
     "${XDG_DATA_HOME:-$HOME/.local/share}/icons/hicolor/$sz/apps/" 2>/dev/null || true
done
cat > "$apps/io.github.neurallinx.NeuralLinx.desktop" <<DESK
[Desktop Entry]
Type=Application
Name=NeuralLinx
Comment=DLSS neural rendering over your games (in the $BOX container)
Exec=distrobox enter $BOX -- "$HERE/neurallinx.sh" run
Icon=io.github.neurallinx.NeuralLinx
StartupWMClass=io.github.neurallinx.NeuralLinx
Terminal=false
Categories=Game;Graphics;
DESK

echo
echo "Done. Launch it from the menu, or:"
echo "  distrobox enter $BOX -- $HERE/neurallinx.sh run"
echo "First, import an NR runtime from a game you own (inside the box or on the host - the home is shared):"
echo "  distrobox enter $BOX -- bash $HERE/scripts/find-runtime.sh"
