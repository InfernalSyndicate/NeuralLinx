#!/usr/bin/env bash
# NeuralLinx system probe.
# Collects what NeuralLinx needs to know about this machine and writes it to
# probe-report.txt next to the project. Read-only: it installs and changes nothing.
#
#   bash scripts/probe.sh
set -u
ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/.." && pwd)"
OUT="$ROOT/probe-report.txt"
exec > >(tee "$OUT") 2>&1

sec() { printf '\n===== %s =====\n' "$1"; }
have() { command -v "$1" >/dev/null 2>&1; }

sec "time / system"
date -Is
uname -a
grep -E '^(PRETTY_NAME|ID|ID_LIKE|VERSION_ID)=' /etc/os-release 2>/dev/null

sec "session"
echo "XDG_CURRENT_DESKTOP=${XDG_CURRENT_DESKTOP:-} XDG_SESSION_TYPE=${XDG_SESSION_TYPE:-}"
echo "WAYLAND_DISPLAY=${WAYLAND_DISPLAY:-} DISPLAY=${DISPLAY:-} GAMESCOPE_WAYLAND_DISPLAY=${GAMESCOPE_WAYLAND_DISPLAY:-}"
for p in kwin_wayland kwin_x11 Hyprland gnome-shell sway niri gamescope cosmic-comp xdg-desktop-portal xdg-desktop-portal-kde xdg-desktop-portal-hyprland xdg-desktop-portal-gnome xdg-desktop-portal-wlr pipewire wireplumber; do
  pgrep -x "$p" >/dev/null 2>&1 && echo "running: $p"
done
ls /usr/share/xdg-desktop-portal/portals/ 2>/dev/null | sed 's/^/portal backend: /'
have plasmashell && plasmashell --version 2>/dev/null

sec "monitors"
if have kscreen-doctor; then kscreen-doctor -o 2>/dev/null | sed 's/\x1b\[[0-9;]*m//g' | grep -E 'Output|Geometry|Modes|HDR|Scale|enabled|priority' | head -40
elif have hyprctl; then hyprctl monitors 2>/dev/null | head -40
elif have wlr-randr; then wlr-randr 2>/dev/null | head -40
elif have xrandr; then xrandr --query 2>/dev/null | grep -E ' connected' ; fi

sec "nvidia driver"
cat /proc/driver/nvidia/version 2>/dev/null
have nvidia-smi && nvidia-smi --query-gpu=name,driver_version,memory.total,pci.bus_id --format=csv 2>/dev/null
pacman -Q 2>/dev/null | grep -iE '^(nvidia|lib32-nvidia|linux-cachyos-nvidia|opencl-nvidia)'

sec "wine-side NGX files shipped by the driver"
for d in /usr/lib/nvidia/wine /usr/lib64/nvidia/wine /usr/lib/x86_64-linux-gnu/nvidia/wine; do
  [ -d "$d" ] && ls -la "$d"
done
ls -la /usr/lib/libnvidia-ngx.so* /usr/lib/x86_64-linux-gnu/libnvidia-ngx.so* 2>/dev/null
python3 - <<'PY'
import glob, struct
def exports(path):
    d = open(path, 'rb').read()
    pe = struct.unpack_from('<I', d, 0x3c)[0]
    magic = struct.unpack_from('<H', d, pe + 24)[0]
    opt = pe + 24
    dd = opt + (96 if magic == 0x10b else 112)
    erva, esz = struct.unpack_from('<II', d, dd)
    nsec = struct.unpack_from('<H', d, pe + 6)[0]
    soff = opt + struct.unpack_from('<H', d, pe + 20)[0]
    secs = []
    for i in range(nsec):
        o = soff + 40 * i
        vsz, va, rsz, raw = struct.unpack_from('<IIII', d, o + 8)
        secs.append((va, max(vsz, rsz), raw))
    def r2o(rva):
        for va, sz, raw in secs:
            if va <= rva < va + sz:
                return rva - va + raw
        raise ValueError(rva)
    if not erva:
        return []
    e = r2o(erva)
    n = struct.unpack_from('<I', d, e + 24)[0]
    names = r2o(struct.unpack_from('<I', d, e + 32)[0])
    out = []
    for i in range(n):
        p = r2o(struct.unpack_from('<I', d, names + 4 * i)[0])
        out.append(d[p:d.index(b'\0', p)].decode())
    return out
for f in sorted(set(glob.glob('/usr/lib*/nvidia/wine/*.dll') + glob.glob('/usr/lib/x86_64-linux-gnu/nvidia/wine/*.dll'))):
    try:
        ex = exports(f)
    except Exception as e:
        print(f, 'export parse failed:', e); continue
    keep = [x for x in ex if 'D3D12' in x or 'VULKAN' in x or 'NGX_Get' in x or 'Init' in x]
    print(f'{f}: {len(ex)} exports; NGX-relevant:')
    for x in keep:
        print('   ', x)
PY

sec "Proton / Wine builds"
for base in "$HOME/.steam/root/compatibilitytools.d" "$HOME/.local/share/Steam/compatibilitytools.d" "$HOME/.steam/steam/compatibilitytools.d" /usr/share/steam/compatibilitytools.d "$HOME/.local/share/Steam/steamapps/common" "$HOME/.steam/steam/steamapps/common"; do
  [ -d "$base" ] || continue
  for d in "$base"/*/; do
    [ -f "$d/proton" ] || continue
    v="$(cat "$d/version" 2>/dev/null | tr '\n' ' ')"
    nvapi="$(ls "$d"/files/lib*/wine/nvapi/x86_64-windows/nvapi64.dll "$d"/files/lib/wine/nvapi/x86_64-windows/nvapi64.dll 2>/dev/null | head -1)"
    vkd3d="$(ls "$d"/files/lib*/wine/vkd3d-proton/x86_64-windows/d3d12.dll "$d"/files/lib/wine/vkd3d-proton/x86_64-windows/d3d12.dll 2>/dev/null | head -1)"
    echo "proton: $d"
    echo "   version: $v"
    echo "   dxvk-nvapi: ${nvapi:-MISSING}   vkd3d-proton: ${vkd3d:-MISSING}"
  done
done
for t in umu-run wine wine64 winetricks protontricks steam; do have "$t" && echo "$t: $(command -v "$t")"; done
have umu-run && umu-run --version 2>/dev/null | head -2

sec "build tools"
for t in x86_64-w64-mingw32-g++ x86_64-w64-mingw32-gcc make gcc; do
  have "$t" && echo "$t: $("$t" --version 2>/dev/null | head -1)" || echo "$t: MISSING"
done
ls /usr/x86_64-w64-mingw32/include/d3d12.h 2>/dev/null || echo "mingw d3d12.h: MISSING"

sec "python + GUI/capture libraries"
python3 --version
python3 - <<'PY'
import importlib
for m in ['numpy', 'cv2', 'gi', 'cairo']:
    try:
        mod = importlib.import_module(m)
        print(f'{m}: ok {getattr(mod, "__version__", "")}')
    except Exception as e:
        print(f'{m}: MISSING ({e.__class__.__name__}: {e})')
try:
    import gi
    for ns, v in [('Gtk', '4.0'), ('Gdk', '4.0'), ('Gst', '1.0'), ('GstApp', '1.0'), ('GstVideo', '1.0'), ('Gtk4LayerShell', '1.0'), ('Gio', '2.0')]:
        try:
            gi.require_version(ns, v)
            importlib.import_module('gi.repository.' + ns)
            print(f'gi {ns} {v}: ok')
        except Exception as e:
            print(f'gi {ns} {v}: MISSING ({e})')
except Exception:
    pass
PY
ls /usr/lib/libgtk4-layer-shell.so* 2>/dev/null || echo "libgtk4-layer-shell: MISSING"
if have gst-inspect-1.0; then
  gst-inspect-1.0 pipewiresrc >/dev/null 2>&1 && echo "gst pipewiresrc: ok" || echo "gst pipewiresrc: MISSING"
  gst-inspect-1.0 --version | head -1
else echo "gst-inspect-1.0: MISSING"; fi
pacman -Q python-gobject gtk4 gtk4-layer-shell gstreamer gst-plugins-base gst-plugin-pipewire python-numpy python-opencv mingw-w64-gcc umu-launcher 2>&1 | sed 's/^/pkg: /'

sec "vulkan"
have vulkaninfo && vulkaninfo --summary 2>/dev/null | grep -E 'deviceName|driverName|driverInfo|apiVersion' | head -8
ls /usr/share/vulkan/icd.d/ 2>/dev/null

sec "shared memory"
df -h /dev/shm | tail -1
touch /dev/shm/neurallinx-probe && rm -f /dev/shm/neurallinx-probe && echo "/dev/shm writable: yes"

sec "NeuralLinx payload"
ls -la "$ROOT/payload/nr"/*/ 2>/dev/null

echo
echo "Report written to: $OUT"
