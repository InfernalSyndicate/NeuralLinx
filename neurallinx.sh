#!/usr/bin/env bash
# NeuralLinx launcher.   ./neurallinx.sh [run|selftest|toggle|profiles|protons|pipeline-test] [options]
set -euo pipefail
HERE="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")" && pwd)"

# gtk4-layer-shell has to be loaded before libwayland-client, which for Python
# means LD_PRELOAD. Only the GTK side needs it; the helper's environment drops it.
if [[ -n "${WAYLAND_DISPLAY:-}" && -z "${NEURALLINX_NO_PRELOAD:-}" ]]; then
  for lib in /usr/lib/libgtk4-layer-shell.so.0 /usr/lib/libgtk4-layer-shell.so \
             /usr/lib64/libgtk4-layer-shell.so.0 /usr/lib/x86_64-linux-gnu/libgtk4-layer-shell.so.0; do
    if [[ -f "$lib" ]]; then
      export LD_PRELOAD="$lib${LD_PRELOAD:+:$LD_PRELOAD}"
      break
    fi
  done
fi

export PYTHONPATH="$HERE${PYTHONPATH:+:$PYTHONPATH}"
exec "${NEURALLINX_PYTHON:-python3}" -m neurallinx "$@"
